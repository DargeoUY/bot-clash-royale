"""Accept private suggestions and route them to the configured recipients."""

import hashlib
import logging
import re
import secrets
import time

import requests

COMMANDS = {"sugerencias_bot", "sugerencias"}
MAX_LENGTH = 800
DISCORD_CHANNEL = "discord_suggestions_channel"
LOG = logging.getLogger(__name__)
NATURAL = re.compile(r"^(?:hola[ ,!.]+)?(?:bot[,:]\s*)?(?:(?:quiero|quisiera|me gustaría) "
                     r"(?:hacer|dejar|enviar|mandar) (?:una )?)?sugerencias?\b", re.I)
DESTINATION = re.compile(r"^(?:para\s+(?:(?:el|mi)\s+)?)?(clan|bot)\b\s*[:.,–-]?\s*(.*)$", re.I | re.S)
GROUP_HELP = "Escribime por privado con el comando de sugerencias para elegir entre clan y bot."
ACKNOWLEDGED = "¡Gracias! Recibí tu sugerencia y quedó pendiente de envío."


def phone_number(value):
    if not value:
        return ""
    if not re.fullmatch(r"\+?[\d ()-]+", value, re.ASCII):
        raise ValueError("Ingresá el número de WhatsApp con código de país, por ejemplo +59899123456.")
    digits = re.sub(r"[^0-9]", "", value)
    if not re.fullmatch(r"[1-9][0-9]{6,14}", digits):
        raise ValueError("Ingresá el número de WhatsApp con código de país, por ejemplo +59899123456.")
    return digits


def parse(text, command=""):
    if command:
        if command not in COMMANDS:
            return None
    else:
        match = NATURAL.match(text)
        if not match:
            return None
        text = text[match.end():].lstrip(" :,-")
    target = DESTINATION.fullmatch(text.strip())
    return (target[1].lower(), target[2]) if target else ("", "")


def help_text(prefix):
    return (f"¿Para quién es tu sugerencia? Mandame {prefix}sugerencias_bot clan seguido del texto "
            f"o {prefix}sugerencias_bot bot seguido del texto.")


def owner_phone(store, db, clan):
    row = db.execute("SELECT phone FROM clan_suggestions WHERE clan=?", (clan,)).fetchone()
    return store.crypto.decrypt(row["phone"]).decode() if row else ""


def player_clan(store, platform, actor, context=None):
    with store.db() as db:
        rows = db.execute("""
            SELECT v.clan, v.player FROM player_verified v
            JOIN clans c ON c.tag=v.clan
            LEFT JOIN members m ON m.clan=v.clan AND m.tag=v.player
            WHERE v.platform=? AND v.actor=?
              AND CASE WHEN v.platform='discord' THEN c.discord IS NOT NULL ELSE c.telegram IS NOT NULL END
              AND (m.present=1 OR (m.present IS NULL AND v.verified>=MAX(?,COALESCE(c.updated, 0))))
            ORDER BY v.clan
        """, (platform, actor, int(time.time()) - 600)).fetchall()
    if context:
        return next((tuple(row) for row in rows if row["clan"] == context), (None, None))
    return tuple(rows[0]) if len(rows) == 1 else (None, None)


def submit(store, source, actor, event, target, message, *, clan=None, player=None):
    message = message.strip()
    if not message:
        return f"Contame qué te gustaría sugerir para el {target}. Incluí el texto junto con el destino."
    if len(message) > MAX_LENGTH:
        return f"Tu sugerencia puede tener hasta {MAX_LENGTH} caracteres."
    event_key = hashlib.sha256(f"{source}:{actor}:{event}".encode()).hexdigest() if event is not None else None
    now = int(time.time())
    with store.db(write=True, timeout=0.75) as db:
        if event_key and db.execute("SELECT 1 FROM suggestion_outbox WHERE event=?", (event_key,)).fetchone():
            return ACKNOWLEDGED
        if target == "clan":
            if not clan:
                return "Para sugerir algo al clan, primero completá tu registro de jugador con el bot."
            info = db.execute("SELECT name,wa_enabled,wa_generation FROM clans WHERE tag=?", (clan,)).fetchone()
            phone = owner_phone(store, db, clan)
            if not info or not info["wa_enabled"] or not phone:
                return "Tu clan todavía no habilitó la recepción de sugerencias por WhatsApp."
            destination, generation = phone + "@s.whatsapp.net", info["wa_generation"]
            body = f"💬 Sugerencia para {info['name']}\n"
        else:
            settings = {row["key"]: store.crypto.decrypt(row["secret"]).decode() for row in db.execute(
                "SELECT * FROM settings WHERE key IN (?, 'discord_token')", (DISCORD_CHANNEL,))}
            destination = settings.get(DISCORD_CHANNEL, "")
            if not settings.get("discord_token") or not re.fullmatch(r"[0-9]{16,22}", destination):
                return "Las sugerencias para el bot todavía no están habilitadas."
            generation = None
            body = "💬 Sugerencia para ClashBot\n"
        sender = f" · {player}" if player else ""
        platform = "WhatsApp" if source == "whatsapp" else source.title()
        body += f"Desde {platform}{sender}\n\n{message}"
        db.execute("""
            INSERT INTO suggestion_outbox
              (event,clan,generation,destination,body,created,available)
            VALUES (?,?,?,?,?,?,?)
        """, (event_key, clan if target == "clan" else None, generation,
              store.crypto.encrypt(destination.encode()), store.crypto.encrypt(body.encode()), now, now))
    return ACKNOWLEDGED


def claim(store, platforms, *, clan=None, generation=None, channel=None):
    now = int(time.time())
    with store.db(write=True) as db:
        if "whatsapp" in platforms:
            info = db.execute("SELECT wa_enabled,wa_generation FROM clans WHERE tag=?", (clan,)).fetchone()
            if not info or not info["wa_enabled"] or info["wa_generation"] != generation:
                return None
            phone = owner_phone(store, db, clan)
            if not phone:
                return None
            destination = phone + "@s.whatsapp.net"
            condition, params = "clan=? AND generation=?", (clan, generation)
        else:
            destination = channel
            condition, params = "clan IS NULL", ()
        jobs = db.execute(f"""
            SELECT * FROM suggestion_outbox WHERE {condition}
            AND sent=0 AND available<=? AND created>? ORDER BY id LIMIT 30
        """, (*params, now, now - 86400)).fetchall()
        for job in jobs:
            if store.crypto.decrypt(job["destination"]).decode() != destination:
                db.execute("UPDATE suggestion_outbox SET sent=-1 WHERE id=?", (job["id"],))
                continue
            lease = secrets.token_urlsafe(18)
            db.execute("UPDATE suggestion_outbox SET available=?,lease=? WHERE id=?", (now + 120, lease, job["id"]))
            return dict(id=job["id"], lease=lease, destination=destination,
                        body=store.crypto.decrypt(job["body"]).decode())
    return None


def finish(store, job_id, lease, success, *, clan=None, platform=None):
    with store.db(write=True) as db:
        db.execute("""
            UPDATE suggestion_outbox SET sent=?,lease=NULL
            WHERE id=? AND lease=? AND sent=0 AND clan IS ?
        """, (int(success), job_id, lease, clan))


def deliver(store):
    from .platforms import discord

    with store.db(write=True) as db:
        db.execute("DELETE FROM suggestion_outbox WHERE created<=?", (int(time.time()) - 86400,))
    settings = store.get_settings()
    channel = settings.get(DISCORD_CHANNEL)
    token = settings.get("discord_token")
    if not token or not channel or not re.fullmatch(r"[0-9]{16,22}", channel):
        return
    for _ in range(10):
        job = claim(store, ("discord",), channel=channel)
        if not job:
            return
        success = False
        try:
            discord(token, "POST", f"/channels/{job['destination']}/messages",
                    {"content": job["body"], "allowed_mentions": {"parse": []},
                     "nonce": f"sug-{job['id']}", "enforce_nonce": True})
            success = True
        except (ValueError, requests.RequestException) as error:
            LOG.warning("No se pudo enviar una sugerencia a Discord (%s).", type(error).__name__)
        finish(store, job["id"], job["lease"], success)
