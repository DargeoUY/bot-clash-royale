"""Cached standings shared by the web and all chat platforms."""
import json
import logging
import re
import secrets
import time
from datetime import datetime, timezone
from html import escape
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

SCHEMA = """
CREATE TABLE IF NOT EXISTS tournaments (
 id INTEGER PRIMARY KEY, clan TEXT NOT NULL REFERENCES clans(tag) ON DELETE CASCADE,
 tag TEXT NOT NULL, title TEXT NOT NULL, starts INTEGER NOT NULL, ends INTEGER NOT NULL,
 zone TEXT NOT NULL, slug TEXT UNIQUE, guild TEXT, next_poll INTEGER NOT NULL,
 observed INTEGER, snapshot TEXT, complete INTEGER NOT NULL DEFAULT 0,
 delivered TEXT, archived INTEGER NOT NULL DEFAULT 0, UNIQUE(clan,tag)
);
CREATE INDEX IF NOT EXISTS tournaments_due ON tournaments(complete,next_poll);
CREATE TABLE IF NOT EXISTS tournament_channels (
 guild TEXT NOT NULL, kind TEXT NOT NULL, channel TEXT NOT NULL, PRIMARY KEY(guild,kind)
);
CREATE TABLE IF NOT EXISTS tournament_messages (
 guild TEXT PRIMARY KEY, channel TEXT NOT NULL, message TEXT NOT NULL, previous TEXT
);
"""
INTERVAL = 60
LOG = logging.getLogger(__name__)


def normalize_tag(value):
    value = "#" + value.strip().upper().lstrip("#")
    if not re.fullmatch(r"#[0289PYLQGRJCUV]{3,15}", value):
        raise ValueError("Ingresá el tag del torneo tal como figura en Clash Royale.")
    return value


def local_timestamp(value, zone):
    try:
        local = datetime.strptime(value, "%Y-%m-%dT%H:%M")
    except ValueError as exc:
        raise ValueError("Elegí fecha y hora de inicio y cierre.") from exc
    possibilities = set()
    for fold in (0, 1):
        candidate = local.replace(tzinfo=zone, fold=fold)
        utc = candidate.astimezone(timezone.utc)
        if utc.astimezone(zone).replace(tzinfo=None) == local:
            possibilities.add(int(utc.timestamp()))
    if len(possibilities) != 1:
        raise ValueError("Esa hora es ambigua o no existe por el cambio de horario. Elegí otra.")
    return possibilities.pop()


def schedule(form):
    zone = form.get("zone", "").strip()
    try:
        tz = ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("Ingresá una zona horaria válida, por ejemplo America/Montevideo.") from exc
    starts = local_timestamp(form.get("start", ""), tz)
    ends = local_timestamp(form.get("end", ""), tz)
    if ends <= max(starts, int(time.time())):
        raise ValueError("El cierre debe ser posterior al inicio y estar en el futuro.")
    title = " ".join(form.get("title", "").split())
    if len(title) > 80:
        raise ValueError("El nombre admite hasta 80 caracteres.")
    tournament = normalize_tag(form.get("tag", ""))
    return tournament, title or tournament, starts, ends, zone


def display_time(stamp, zone):
    return datetime.fromtimestamp(stamp, ZoneInfo(zone)).strftime("%d/%m/%Y %H:%M %Z") if stamp else None


def public_url(origin, slug):
    return f"{origin.rstrip('/')}/torneos/{slug}" if origin and slug else ""


def prepare(row, now=None):
    data = dict(row)
    now = int(time.time()) if now is None else now
    data["data"] = json.loads(row["snapshot"]) if row["snapshot"] else {}
    if data["title"] == data["tag"]:
        data["title"] = data["data"].get("name") or data["tag"]
    data["state"] = ("Finalizado" if row["complete"] or now >= row["ends"] else
                     "Programado" if now < row["starts"] else "En seguimiento")
    for key in ("starts", "ends", "observed"):
        data[key + "_label"] = display_time(row[key], row["zone"])
    return data


def snapshot(payload, tag):
    if payload.get("tag") != tag or not isinstance(payload.get("membersList"), list):
        raise ValueError("Respuesta de torneo incompleta")
    rows = []
    for member in payload["membersList"]:
        rank, score = member.get("rank"), member.get("score")
        if type(rank) is int and rank > 0 and type(score) is int and isinstance(member.get("name"), str):
            rows.append({"rank": rank, "name": " ".join(member["name"].split())[:80], "score": score})
    status = payload.get("status")
    return {"name": str(payload.get("name") or tag)[:80], "status": status,
            "rows": sorted(rows, key=lambda item: item["rank"])}


def poll(store, api, now=None):
    from .sync import Deferred

    clock = time.time if now is None else lambda: now
    now = int(clock())
    with store.db() as db:
        closing = db.execute("SELECT 1 FROM tournaments WHERE complete=0 AND ends<=? LIMIT 1", (now,)).fetchone()
        due = db.execute("""SELECT tag FROM tournaments WHERE complete=0 AND
            starts<=? AND ends>? AND next_poll<=? GROUP BY tag ORDER BY MIN(next_poll),tag LIMIT 20""", (now, now, now)).fetchall()
    if closing:
        with store.db(write=True) as db:
            db.execute("UPDATE tournaments SET complete=1 WHERE complete=0 AND ends<=?", (now,))
    deadline = time.monotonic() + 12
    for item in due:
        if time.monotonic() >= deadline:
            break
        stamp = clock()
        params = (item["tag"], stamp, stamp, stamp)
        with store.db(write=True) as db:
            remaining = db.execute("""SELECT MAX(ends) FROM tournaments WHERE tag=? AND complete=0
                AND starts<=? AND ends>? AND next_poll<=?""", params).fetchone()[0]
            if remaining is None:
                continue
            db.execute("""UPDATE tournaments SET next_poll=? WHERE tag=? AND complete=0
                AND starts<=? AND ends>? AND next_poll<=?""", (int(stamp) + INTERVAL, *params))
        try:
            budget = min(deadline, time.monotonic() + remaining - clock())
            if budget <= time.monotonic():
                continue
            data = snapshot(api.get("/tournaments/" + quote(item["tag"], safe=""), budget), item["tag"])
        except (Deferred, requests.RequestException, ValueError, AttributeError):
            continue
        observed = int(clock())
        with store.db(write=True) as db:
            db.execute("""UPDATE tournaments SET snapshot=?,observed=?,complete=? WHERE tag=? AND
                complete=0 AND starts<=? AND ends>?""",
                (json.dumps(data, ensure_ascii=False), observed, int(data["status"] == "ended"),
                 item["tag"], stamp, stamp))


def share(db, clan, identity):
    slug = secrets.token_urlsafe(18)
    db.execute("UPDATE tournaments SET slug=COALESCE(slug,?) WHERE clan=? AND id=?", (slug, clan, identity))


def standings_text(event, limit):
    rows = event["data"].get("rows", [])[:limit]
    lines = [f"{row['rank']}. {row['name']} · {row['score']}" for row in rows]
    return "\n".join(lines) or "Sin posiciones registradas."


def command(store, clan, args, platform):
    prefix = "!" if platform == "whatsapp" else "/"
    if not clan:
        return "Este grupo todavía no está vinculado a un clan."
    params = [clan]
    clause = ""
    if args:
        if len(args) != 1:
            return f"Usá {prefix}torneo o {prefix}torneo #TAG."
        try:
            params.append(normalize_tag(args[0]))
        except ValueError:
            return f"Usá {prefix}torneo o {prefix}torneo #TAG."
        clause = " AND tag=?"
    with store.db() as db:
        row = db.execute("""SELECT * FROM tournaments WHERE clan=?""" + clause + """
            ORDER BY CASE WHEN complete=0 AND starts<=unixepoch() AND ends>unixepoch() THEN 0
                WHEN complete=0 AND starts>unixepoch() THEN 1 ELSE 2 END,
                CASE WHEN starts>unixepoch() THEN starts ELSE -ends END LIMIT 1""", params).fetchone()
    if not row:
        return "No hay un torneo registrado para esa consulta en este clan."
    event = prepare(row)
    link = public_url(store.get_settings().get("public_url"), event["slug"])
    body = "\n".join(filter(None, (f"{event['title']} · {event['tag']}", event["state"],
                                    standings_text(event, 8),
                                    f"Actualizado: {event['observed_label']}" if event["observed"] else None,
                                    link)))
    return escape(body, quote=False) if platform == "telegram" else body
