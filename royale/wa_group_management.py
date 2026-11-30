"""Provisioning and membership policy for groups created by ClashBot."""
import base64
import re
import time

from flask import abort, request

from .account_security import phone_hash

SCHEMA = """
CREATE TABLE IF NOT EXISTS wa_managed_groups (
 clan TEXT PRIMARY KEY REFERENCES clans(tag) ON DELETE CASCADE,
 group_id TEXT UNIQUE, claim_until INTEGER NOT NULL DEFAULT 0,
 description TEXT NOT NULL DEFAULT '', photo BLOB, revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS wa_group_warnings (
 clan TEXT REFERENCES clans(tag) ON DELETE CASCADE,
 group_id TEXT NOT NULL, phone TEXT NOT NULL, warned INTEGER NOT NULL,
 PRIMARY KEY(clan,group_id,phone)
);
"""
GRACE_SECONDS = 1800
PHONE = re.compile(r"[1-9][0-9]{7,14}")
GROUP = re.compile(r"[0-9-]+@g\.us")
PHOTO_LIMIT = 160 * 1024


def settings(db, clan, description, photo):
    if len(description) > 512:
        raise ValueError("La descripción admite hasta 512 caracteres.")
    if photo is not None and (len(photo) > PHOTO_LIMIT or not (
            photo.startswith(b"\xff\xd8\xff") or photo.startswith(b"\x89PNG\r\n\x1a\n"))):
        raise ValueError("Subí una foto JPG o PNG de hasta 160 KB.")
    db.execute("""INSERT INTO wa_managed_groups(clan,description,photo,revision) VALUES (?,?,?,1)
        ON CONFLICT(clan) DO UPDATE SET description=excluded.description,
        photo=COALESCE(excluded.photo,wa_managed_groups.photo),revision=wa_managed_groups.revision+1""",
        (clan, description, photo))


def registered(db, clan, phone):
    return db.execute("""SELECT a.role FROM wa_players w
        JOIN web_profiles p ON p.clan=w.clan AND p.player=w.player AND p.blocked=0
        JOIN members m ON m.clan=w.clan AND m.tag=w.player AND m.present=1
        LEFT JOIN access a ON a.clan=p.clan AND a.user_id=p.user_id
        WHERE w.clan=? AND w.phone=?""", (clan, phone)).fetchone()


def register(app, store, bridge_auth):
    @app.post("/integraciones/whatsapp/gestionar-grupo")
    def bridge_manage_group():
        bridge_auth()
        body = request.get_json()
        if not isinstance(body, dict):
            abort(400)
        clan, generation = body.get("clan"), body.get("generation")
        action = body.get("action")
        now = int(time.time())
        with store.db(write=True) as db:
            info = db.execute("SELECT * FROM clans WHERE tag=? AND wa_enabled=1 AND wa_generation=?",
                              (clan, generation)).fetchone()
            if not info:
                abort(409)
            db.execute("INSERT OR IGNORE INTO wa_managed_groups(clan) VALUES (?)", (clan,))
            config = db.execute("SELECT * FROM wa_managed_groups WHERE clan=?", (clan,)).fetchone()
            group = body.get("group")
            if action == "prepare":
                if config["group_id"]:
                    if not info["wa_group"]:
                        db.execute("UPDATE clans SET wa_group=? WHERE tag=?", (config["group_id"], clan))
                    return {"group": config["group_id"] if not info["wa_group"] or info["wa_group"] == config["group_id"] else None}
                if info["wa_group"] or config["claim_until"] > now:
                    return {"group": None}
                db.execute("UPDATE wa_managed_groups SET claim_until=? WHERE clan=?", (now + 600, clan))
                return {"create": True, "name": info["name"][:100]}
            if action == "created":
                if not isinstance(group, str) or not GROUP.fullmatch(group) or (
                        info["wa_group"] and info["wa_group"] != group) or (
                        config["group_id"] and config["group_id"] != group):
                    abort(409)
                db.execute("UPDATE wa_managed_groups SET group_id=? WHERE clan=?", (group, clan))
                db.execute("UPDATE clans SET wa_group=? WHERE tag=?", (group, clan))
                return {"group": group}
            if not group or group != info["wa_group"] or group != config["group_id"]:
                abort(409)
            if action == "settings":
                photo = config["photo"]
                return {"name": info["name"][:100], "description": config["description"],
                        "revision": config["revision"], "photo": base64.b64encode(photo).decode() if photo else None}
            number = body.get("phone")
            if not isinstance(number, str) or not PHONE.fullmatch(number):
                abort(400)
            phone = phone_hash(app.secret_key, number)
            key = (clan, group, phone)
            person = registered(db, clan, phone)
            if person or action == "left":
                db.execute("DELETE FROM wa_group_warnings WHERE clan=? AND group_id=? AND phone=?", key)
                return {"action": "promote" if person and person["role"] in {"lider", "sublider"} else "keep"}
            origin = store.get_settings().get("public_url")
            if not origin:
                return {"action": "keep"}
            if action == "warned":
                db.execute("INSERT OR IGNORE INTO wa_group_warnings VALUES (?,?,?,?)", (*key, now))
                return {"action": "keep"}
            if action != "check":
                abort(400)
            warned = db.execute("SELECT warned FROM wa_group_warnings WHERE clan=? AND group_id=? AND phone=?", key).fetchone()
            if not warned:
                return {"action": "warn", "url": origin.rstrip("/") + "/registro"}
            fresh_roster = info["updated"] and info["updated"] >= now - 900
            return {"action": "remove" if fresh_roster and warned["warned"] + GRACE_SECONDS <= now else "keep"}
