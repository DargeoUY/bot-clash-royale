"""Publishes tournament standings to dedicated, read-only clan channels."""
import hashlib
import logging

import requests

from .platforms import DiscordError, channel_overwrites, discord, remember_channel
from .tournaments import prepare, public_url, standings_text

LOG = logging.getLogger(__name__)
NAMES = {"live": "torneos-en-vivo", "history": "historial-de-torneos"}


def channels(store, token, guild):
    path = f"/guilds/{guild}/channels"
    existing = discord(token, "GET", path)
    bot = discord(token, "GET", "/users/@me")["id"]
    overwrites = channel_overwrites(guild, bot, [], read_only=True)
    result = {}
    for kind, name in NAMES.items():
        topic = f"ClashBot · torneos · {guild} · {kind}"
        channel = next((item for item in existing if item.get("topic") == topic and item["type"] == 0), None)
        if channel is None:
            channel = discord(token, "POST", path, {"name": name, "type": 0, "topic": topic,
                                                   "permission_overwrites": overwrites})
        elif {entry["id"]: (str(entry["allow"]), str(entry["deny"])) for entry in channel.get("permission_overwrites", [])} != {
            entry["id"]: (entry["allow"], entry["deny"]) for entry in overwrites
        }:
            discord(token, "PATCH", f"/channels/{channel['id']}", {"permission_overwrites": overwrites})
        identity = channel["id"]
        remember_channel(store, guild, identity)
        result[kind] = identity
    with store.db(write=True) as db:
        db.executemany("INSERT OR REPLACE INTO tournament_channels VALUES (?,?,?)",
                       [(guild, kind, identity) for kind, identity in result.items()])
    return result


def publish(token, channel, content, key):
    nonce = hashlib.sha256(key.encode()).hexdigest()[:24]
    return discord(token, "POST", f"/channels/{channel}/messages",
                   {"content": content, "allowed_mentions": {"parse": []}, "nonce": nonce, "enforce_nonce": True})["id"]


def clear_previous(store, token, guild, entry):
    if not entry or not entry["previous"]:
        return
    try:
        discord(token, "DELETE", f"/channels/{entry['channel']}/messages/{entry['previous']}")
    except DiscordError as exc:
        if exc.status != 404:
            raise
    with store.db(write=True) as db:
        db.execute("UPDATE tournament_messages SET previous=NULL WHERE guild=?", (guild,))


def deliver(store):
    cfg = store.get_settings()
    token = cfg.get("discord_token")
    if not token:
        return
    with store.db() as db:
        waiting = db.execute("""SELECT t.* FROM tournaments t JOIN clans c ON c.tag=t.clan AND c.discord=t.guild
            WHERE (t.complete=1 AND t.archived=0) OR (t.complete=0 AND t.observed IS NOT NULL)
            ORDER BY t.ends,t.id""").fetchall()
        pending = db.execute("""SELECT m.* FROM tournament_messages m JOIN clans c ON c.discord=m.guild
            WHERE m.previous IS NOT NULL""").fetchall()
        scheduled = db.execute("""SELECT DISTINCT t.guild FROM tournaments t JOIN clans c ON c.tag=t.clan
            AND c.discord=t.guild WHERE t.complete=0 AND NOT EXISTS
            (SELECT 1 FROM tournament_channels ch WHERE ch.guild=t.guild AND ch.kind='live')""").fetchall()
        closed = db.execute("""SELECT m.* FROM tournament_messages m JOIN clans c ON c.discord=m.guild
            WHERE NOT EXISTS (SELECT 1 FROM tournaments t WHERE t.guild=m.guild AND t.clan=c.tag
                              AND t.complete=0 AND t.observed IS NOT NULL)""").fetchall()
    blocked = set()
    for row in scheduled:
        try:
            channels(store, token, row["guild"])
        except (DiscordError, requests.RequestException):
            blocked.add(row["guild"])
    for entry in closed:
        try:
            clear_previous(store, token, entry["guild"], entry)
            clear_previous(store, token, entry["guild"], {"channel": entry["channel"], "previous": entry["message"]})
        except (DiscordError, requests.RequestException):
            blocked.add(entry["guild"])
        else:
            with store.db(write=True) as db:
                db.execute("DELETE FROM tournament_messages WHERE guild=?", (entry["guild"],))
    closed_guilds = {entry["guild"] for entry in closed}
    for entry in pending:
        if entry["guild"] in closed_guilds:
            continue
        try:
            clear_previous(store, token, entry["guild"], entry)
        except (DiscordError, requests.RequestException):
            blocked.add(entry["guild"])
    live = {}
    for row in waiting:
        if not row["complete"]:
            live.setdefault(row["guild"], []).append(row)
            continue
        if row["guild"] in blocked:
            continue
        try:
            send(store, cfg, token, row["guild"], [row], history=True)
        except (DiscordError, requests.RequestException):
            LOG.warning("No se pudo publicar el cierre de torneo en Discord.")
    for guild, rows in live.items():
        if guild in blocked:
            continue
        try:
            send(store, cfg, token, guild, rows)
        except (DiscordError, requests.RequestException):
            LOG.warning("No se pudo actualizar la tabla de torneos en Discord.")


def send(store, cfg, token, guild, rows, history=False):
    events = [prepare(row) for row in rows]
    blocks = []
    for event in events:
        label = "Resultado oficial" if event["data"].get("status") == "ended" else (
            "Última tabla registrada" if history else "En seguimiento")
        link = public_url(cfg.get("public_url"), event["slug"])
        blocks.append("\n".join(filter(None, (f"{event['title']} · {event['tag']} · {label}",
                       standings_text(event, 10 if len(events) == 1 else 3),
                       event["observed_label"], link))))
    content = "\n\n".join(blocks)
    if len(content) > 1900:
        content = content[:1850] + "\n… Consultá el resto en el panel."
    digest = hashlib.sha256(content.encode()).hexdigest()
    with store.db() as db:
        saved = dict(db.execute("SELECT kind,channel FROM tournament_channels WHERE guild=?", (guild,)))
        entry = db.execute("SELECT * FROM tournament_messages WHERE guild=?", (guild,)).fetchone()
    if not history and entry and all(row["delivered"] == digest for row in rows):
        return
    kind = "history" if history else "live"
    if kind not in saved:
        saved = channels(store, token, guild)
    channel = saved[kind]
    identity = str(rows[0]["id"]) if history else f"{digest}:{entry['message'] if entry else ''}"
    try:
        message = publish(token, channel, content, f"{channel}:{identity}")
    except DiscordError as exc:
        if exc.status != 404:
            raise
        channel = channels(store, token, guild)[kind]
        message = publish(token, channel, content, f"{channel}:{identity}")
    with store.db(write=True) as db:
        if history:
            db.execute("UPDATE tournaments SET archived=1 WHERE id=?", (rows[0]["id"],))
            return
        previous = entry["message"] if entry and entry["channel"] == channel and entry["message"] != message else None
        db.execute("INSERT OR REPLACE INTO tournament_messages VALUES (?,?,?,?)", (guild, channel, message, previous))
        db.executemany("UPDATE tournaments SET delivered=? WHERE id=?", [(digest, row["id"]) for row in rows])
    clear_previous(store, token, guild, {"channel": channel, "previous": previous})
