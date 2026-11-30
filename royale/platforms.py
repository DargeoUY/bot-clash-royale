import json
import hashlib
import logging
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

import requests
from cryptography.fernet import InvalidToken

from . import player_verification, suggestions
from .decks import add_podium_decks, game_deck_url, share_origin
from .rankings import METRICS, TZ, command_reply, tag

LOG = logging.getLogger(__name__)
RANKING_GROUPS = {
    "🏆 Rankings · Copas": {
        "copas-semanal": "copas-semanales",
        "copas-mensual": "copas-mensuales",
        "copas": "copas-actuales",
    },
    "⚔️ Rankings · Guerra": {
        "rio-semanal": "rio-semanal",
        "rio-mensual": "rio-mensual",
        "rio": "fama-de-guerra",
        "mazos": "mazos-de-guerra",
    },
    "📊 Rankings · Actividad": {
        "donaciones": "donaciones",
        "participacion-semanal": "participacion-semanal",
        "participacion-mensual": "participacion-mensual",
    },
}
RANKING_CHANNELS = {metric: channel for group in RANKING_GROUPS.values() for metric, channel in group.items()}
CATEGORIES = {
    "📢 Inicio": ["bienvenida", "despedidas", "reglas", "como-registrarte", "anuncios"],
    "💬 Comunidad": ["chat-general", "comandos", "memes", "clips-y-capturas", "dudas"],
    "🃏 Clash Royale": ["estrategias", "batallas-amistosas", "ranking", "ganadores-y-mazos", "torneos"],
    **{name: list(group.values()) for name, group in RANKING_GROUPS.items()},
    "🛡️ Clan": ["clan-oficial", "guerras-de-clan", "reclutamiento"],
    "🎫 Soporte": ["abrir-ticket"],
    "🔒 Administración": ["gestion-del-clan", "avisos-inactividad", "soporte-del-equipo"],
    "🎧 Voz": ["General", "Duelo 1v1", "Escuadra"],
}
ROLES = {
    "Miembro": 0x557CE1,
    "👑 Dueño / Líder": 0xF5C555, "⭐ Sublíder": 0xFD9D44, "🛡️ Administrador": 0x5468FF,
    "🔧 Moderador": 0x33C479, "🤝 Soporte": 0xF9D64A, "🏆 Jugador profesional": 0xF08E34,
    "⚔️ Competitivo": 0xCA524A, "🎯 Casual": 0x31AFE0, "🆕 Novato": 0xEF504D,
    **{f"🔰 {start}–{start + 100}": 0x8292A7 for start in range(0, 500, 100)},
}
PRIVATE_CATEGORY = "🔒 Administración"
STAFF_ROLES = ("👑 Dueño / Líder", "⭐ Sublíder", "🛡️ Administrador", "🔧 Moderador", "🤝 Soporte")
READ_ONLY = {"bienvenida", "despedidas", "reglas", "como-registrarte", "anuncios",
             "ganadores-y-mazos", *RANKING_CHANNELS.values()}
LAYOUT_KEYS = {"bienvenida": "bienvenida", "despedidas": "despedidas", "ganadores-y-mazos": "ganadores",
               "avisos-inactividad": "inactivos"}
VIEW_CHANNEL = 1 << 10
SEND_HISTORY = (1 << 11) | (1 << 16)
PUBLISH_CONTENT = (1 << 14) | (1 << 15)
THREAD_SEND = (1 << 35) | (1 << 36) | (1 << 38)
USE_COMMANDS = 1 << 31

MANAGE_GUILD = 32
ADMIN = 8
MANAGE_CHANNELS = 16
MANAGE_ROLES = 268435456
VIEW_AUDIT_LOG = 128
BOT_PERMISSIONS = MANAGE_CHANNELS | VIEW_AUDIT_LOG | VIEW_CHANNEL | SEND_HISTORY | PUBLISH_CONTENT | MANAGE_ROLES
CHOICES = [{"name": label, "value": key} for key, (label, _) in METRICS.items()]
COMMANDS = [
    {"name": "ranking", "description": "Consultá los rankings del clan", "contexts": [0], "options": [
        {"name": "tipo", "description": "Ranking a consultar", "type": 3, "choices": CHOICES}]},
    {"name": "mazos", "description": "Mostrá las cartas del mazo de cualquier jugador del clan", "contexts": [0], "options": [
        {"name": "jugador", "description": "Tag de jugador de Clash Royale", "type": 3, "required": True},
        {"name": "tipo", "description": "Ranking o período", "type": 3, "choices": CHOICES},
        {"name": "mazo", "description": "Número de mazo", "type": 4, "min_value": 1, "max_value": 4},
    ]},
    {"name": "clan", "description": "Información del clan", "contexts": [0]},
    {"name": "ayuda", "description": "Comandos disponibles", "contexts": [0]},
    {"name": "registrar", "description": "Registrá tu jugador de Clash Royale", "contexts": [0], "options": [
        {"name": "tag", "description": "Tu tag de jugador, tal como aparece en el juego", "type": 3, "required": True}]},
    {"name": "sugerencias_bot", "description": "Enviá una sugerencia para tu clan o para ClashBot",
     "contexts": [0, 1], "integration_types": [0], "options": [
         {"name": "destino", "description": "Quién recibe la sugerencia", "type": 3, "required": True,
          "choices": [{"name": "Mi clan", "value": "clan"}, {"name": "ClashBot", "value": "bot"}]},
         {"name": "mensaje", "description": "Tu sugerencia", "type": 3, "required": True,
          "max_length": suggestions.MAX_LENGTH}]},
    {"name": "vincular", "description": "Vinculá este servidor con el código del lobby", "contexts": [0],
     "default_member_permissions": str(MANAGE_GUILD), "options": [
         {"name": "codigo", "description": "Código temporal del lobby", "type": 3, "required": True}]},
    {"name": "crear-servidor", "description": "Creá los canales y roles del clan en español", "contexts": [0],
     "default_member_permissions": str(MANAGE_GUILD), "options": [
         {"name": "confirmar", "description": "Confirmá que querés crear la estructura", "type": 5, "required": True}]},
    {"name": "eliminar-canales", "description": "Eliminá los canales y categorías creados por el bot", "contexts": [0],
     "default_member_permissions": str(MANAGE_GUILD), "options": [
         {"name": "confirmar", "description": "Confirmá el borrado definitivo de los canales", "type": 5, "required": True}]},
]

COMMAND_NAMES = {command["name"] for command in COMMANDS}
SERVER_ACTIONS = {"crear-servidor": MANAGE_CHANNELS | MANAGE_ROLES, "eliminar-canales": MANAGE_CHANNELS}
ADMIN_COMMANDS = {*SERVER_ACTIONS, "vincular"}


class DiscordError(ValueError):
    def __init__(self, status):
        self.status = status
        super().__init__(f"Discord rechazó la operación ({status}). Revisá la configuración y los permisos del bot.")


def discord_invite(app):
    return "https://discord.com/oauth2/authorize?" + urlencode(
        {"client_id": app, "scope": "bot applications.commands", "permissions": BOT_PERMISSIONS})

def link_clan(store, code, platform, binding):
    if platform not in ("discord", "telegram") or not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", code):
        return "Código inválido o vencido."
    digest = hashlib.sha256(code.encode()).hexdigest()
    with store.db(write=True) as db:
        row = db.execute("SELECT clan FROM links WHERE digest=? AND platform=? AND expires>=?",
                         (digest, platform, int(time.time()))).fetchone()
        if not row:
            return "Código inválido o vencido."
        clan = row["clan"]
        if db.execute(f"SELECT tag FROM clans WHERE {platform}=? AND tag!=?", (binding, clan)).fetchone():
            return "Este grupo o servidor ya está vinculado a otro clan."
        current = db.execute(f"SELECT {platform} FROM clans WHERE tag=?", (clan,)).fetchone()[0]
        if current and current != binding:
            return "Desvinculá el grupo anterior desde el lobby antes de cambiarlo."
        db.execute(f"UPDATE clans SET {platform}=? WHERE tag=?", (binding, clan))
        db.execute("DELETE FROM links WHERE clan=? AND platform=?", (clan, platform))
        db.execute("INSERT INTO audit(at,actor,clan,action) VALUES (?,?,?,?)",
                   (int(time.time()), platform, clan, "vincular"))
        return f"Vinculado al clan {clan}."

def registered_clan(store, platform, binding):
    with store.db() as db:
        row = db.execute(f"SELECT tag FROM clans WHERE {platform}=?", (binding,)).fetchone()
    return row["tag"] if row else None

def telegram(token, method, data):
    r = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=data, timeout=(4, 8))
    result = r.json()
    if not r.ok or not result.get("ok"):
        raise ValueError(f"Telegram rechazó {method} ({r.status_code}).")
    return result["result"]

def discord(token, method, path, data=None):
    for _ in range(4):
        r = requests.request(method, "https://discord.com/api/v10" + path,
                             headers={"User-Agent": "DiscordBot (https://github.com/DargeoUY/bot-clash-royale, 3)", **({"Authorization": f"Bot {token}"} if token else {})},
                             json=data, timeout=(4, 10))
        if r.status_code != 429:
            break
        time.sleep(min(15, max(0.1, float(r.json().get("retry_after", 1)))))
    if not r.ok:
        raise DiscordError(r.status_code)
    return r.json() if r.content else None

def remember_channel(store, guild, channel):
    with store.db(write=True) as db:
        db.execute("INSERT OR IGNORE INTO discord_created_channels VALUES (?,?)", (guild, channel))


def channel_overwrites(guild, bot, staff, *, private=False, read_only=False):
    def permissions(identity, kind, allow=0, deny=0):
        return {"id": identity, "type": kind, "allow": str(allow), "deny": str(deny)}

    entries = [permissions(guild, 0, allow=USE_COMMANDS if read_only and not private else 0,
                           deny=(VIEW_CHANNEL if private else 0) | ((1 << 11) | THREAD_SEND if read_only else 0))]
    if bot:
        entries.append(permissions(bot, 1, allow=VIEW_CHANNEL | SEND_HISTORY | PUBLISH_CONTENT))
    if private:
        entries.extend(permissions(role, 0, allow=VIEW_CHANNEL | SEND_HISTORY) for role in staff)
    return entries


def private_text_channel(channel, guild):
    return (isinstance(channel, dict) and channel.get("guild_id") == guild and channel.get("type") in (0, 5)
            and any(entry.get("id") == guild and int(entry.get("deny", "0")) & VIEW_CHANNEL
                    for entry in channel.get("permission_overwrites", [])))


def add_member_role(store, token, guild, member):
    with store.db() as db:
        role = db.execute("SELECT discord_id FROM discord_layout WHERE guild=? AND layout_key='miembro'",
                          (guild,)).fetchone()
    if role:
        roles = discord(token, "GET", f"/guilds/{guild}/roles")
        if any(item["id"] == role["discord_id"] and not item.get("managed")
               and int(item.get("permissions", "0")) == 0 for item in roles):
            discord(token, "PUT", f"/guilds/{guild}/members/{member}/roles/{role['discord_id']}")


def setup_guild(token, guild, store):
    path = f"/guilds/{guild}"
    channels = discord(token, "GET", path + "/channels")
    listed_roles = discord(token, "GET", path + "/roles")
    roles = {role["name"]: role["id"] for role in listed_roles}
    safe_member = next((role["id"] for role in listed_roles if role["name"] == "Miembro" and
                        not role.get("managed") and int(role.get("permissions", "0")) == 0), None)
    if safe_member:
        roles["Miembro"] = safe_member
    else:
        roles.pop("Miembro", None)
    with store.db() as db:
        owned = {row["channel"] for row in db.execute("SELECT channel FROM discord_created_channels WHERE guild=?", (guild,))}
        saved = dict(db.execute("SELECT layout_key,discord_id FROM discord_layout WHERE guild=?", (guild,)))
    by_id = {channel["id"]: channel for channel in channels}
    created_channels = created_roles = 0
    for name, color in ROLES.items():
        if name not in roles:
            created = discord(token, "POST", path + "/roles",
                              {"name": name, "colors": {"primary_color": color}, "permissions": "0",
                               "hoist": name in STAFF_ROLES})
            roles[name] = created["id"]
            created_roles += 1
    user = discord(token, "GET", "/users/@me")
    bot = user.get("id") if isinstance(user, dict) else None
    staff = [roles[role] for role in STAFF_ROLES]
    rank_ids = {}
    layout = {"miembro": roles["Miembro"]}
    metric_by_name = {name: metric for metric, name in RANKING_CHANNELS.items()}

    def provision(key, config, private=False):
        nonlocal created_channels
        existing = by_id.get(saved.get(key))
        if existing and (existing["type"] != config["type"] or (private and existing["id"] not in owned)):
            existing = None
        matches = [channel for channel in channels if channel["type"] == config["type"]
                   and channel["name"] == config["name"] and channel.get("parent_id") == config.get("parent_id")]
        if not existing:
            existing = next((item for item in matches if item["id"] in owned), None)
        if not existing and config["name"] == "soporte-del-equipo":
            existing = next((item for item in channels if item["name"] == config["name"]
                             and item["type"] == 0 and item["id"] in owned), None)
        if not existing and not private and matches:
            existing = matches[0]
        if not existing:
            existing = discord(token, "POST", path + "/channels", config)
            remember_channel(store, guild, existing["id"])
            created_channels += 1
        elif existing["id"] in owned and "permission_overwrites" in config:
            current = {item["id"]: (str(item["type"]), str(item["allow"]), str(item["deny"]))
                       for item in existing.get("permission_overwrites", [])}
            updates = config["permission_overwrites"]
            desired = {item["id"]: (str(item["type"]), item["allow"], item["deny"]) for item in updates}
            missing = any(current.get(identity) != values for identity, values in desired.items())
            move = private and config.get("parent_id") != existing.get("parent_id")
            if missing or (private and current != desired) or move:
                extras = [] if private else [item for item in existing.get("permission_overwrites", [])
                                              if item["id"] not in desired]
                patch = {"permission_overwrites": [*updates, *extras]}
                if move:
                    patch["parent_id"] = config["parent_id"]
                discord(token, "PATCH", f"/channels/{existing['id']}", patch)
        layout[key] = existing["id"]
        return existing["id"]

    for name, children in CATEGORIES.items():
        private = name == PRIVATE_CATEGORY
        category = {"name": name, "type": 4}
        if private:
            category["permission_overwrites"] = channel_overwrites(guild, bot, staff, private=True)
        parent = provision("category:" + name, category, private)
        mode = 2 if name == "🎧 Voz" else 0
        for name_in_category in children:
            config = {"name": name_in_category, "type": mode, "parent_id": parent}
            if private or name_in_category in READ_ONLY:
                config["permission_overwrites"] = channel_overwrites(
                    guild, bot, staff, private=private, read_only=name_in_category in READ_ONLY)
            metric = metric_by_name.get(name_in_category)
            if metric:
                config["topic"] = f"{METRICS[metric][0]}. Escribí /ranking en este canal."
            elif name_in_category == "como-registrarte":
                config["topic"] = "Usá /registrar con el tag de tu perfil de Clash Royale."
            channel = provision("channel:" + name_in_category, config, private)
            if metric:
                rank_ids[metric] = channel
            key = LAYOUT_KEYS.get(name_in_category)
            if key:
                layout[key] = channel
    with store.db(write=True) as db:
        db.execute("DELETE FROM discord_ranking_channels WHERE guild=?", (guild,))
        db.executemany("INSERT INTO discord_ranking_channels VALUES (?,?,?)",
                       [(guild, metric, channel) for metric, channel in rank_ids.items()])
        db.executemany("INSERT OR REPLACE INTO discord_layout VALUES (?,?,?)",
                       [(guild, key, identity) for key, identity in layout.items()])
    return f"Se crearon {created_channels} canales o categorías y {created_roles} roles. Los existentes se reutilizaron."


def recover_created_channels(token, guild, app, existing):
    # Discord uses the application ID as the bot user's ID. Only channel-create
    # entries by this bot can establish ownership for pre-upgrade channels.
    before = {}
    recovered = set()
    if not existing:
        return recovered
    while True:
        query = urlencode({"user_id": app, "action_type": 10, "limit": 100, **before})
        page = discord(token, "GET", f"/guilds/{guild}/audit-logs?{query}")["audit_log_entries"]
        recovered.update(entry["target_id"] for entry in page
                         if entry.get("user_id") == app and entry.get("action_type") == 10
                         and entry.get("target_id") in existing)
        if len(page) < 100 or recovered == existing:
            return recovered
        before = {"before": page[-1]["id"]}


def cleanup_guild(token, guild, store, app, source_channel):
    channels = {c["id"]: c for c in discord(token, "GET", f"/guilds/{guild}/channels")}
    with store.db() as db:
        tracked = {r["channel"] for r in db.execute(
            "SELECT channel FROM discord_created_channels WHERE guild=?", (guild,))}
    owned = tracked & channels.keys()
    audit_note = ""
    try:
        owned.update(recover_created_channels(token, guild, app, channels.keys() - owned))
    except DiscordError as error:
        if error.status != 403:
            raise
        audit_note = " Dale al bot permiso para ver el registro de auditoría si querés recuperar canales de la versión anterior."
    if source_channel in owned or (source_channel and source_channel not in channels):
        return "Ejecutá /eliminar-canales desde un canal de texto ajeno a la plantilla, fuera de hilos."
    removed = tracked - channels.keys()
    deleted = retained = failed = 0
    for channel in sorted(owned, key=lambda key: channels[key]["type"] == 4):
        if channels[channel]["type"] == 4 and any(c.get("parent_id") == channel for c in channels.values()):
            retained += 1
            continue
        try:
            discord(token, "DELETE", f"/channels/{channel}")
            deleted += 1
        except DiscordError as error:
            if error.status != 404:
                failed += 1
                continue
        del channels[channel]
        removed.add(channel)
    with store.db(write=True) as db:
        for channel in removed:
            db.execute("DELETE FROM discord_created_channels WHERE guild=? AND channel=?", (guild, channel))
            db.execute("DELETE FROM discord_ranking_channels WHERE guild=? AND channel=?", (guild, channel))
            db.execute("DELETE FROM discord_layout WHERE guild=? AND discord_id=? AND layout_key!='miembro'", (guild, channel))
    return (f"Se eliminaron {deleted} canales o categorías. Se conservaron {retained} categorías con canales dentro. "
            f"Fallaron {failed} eliminaciones." + audit_note)


def run_job(store):
    now = int(time.time())
    with store.db(write=True) as db:
        row = db.execute("SELECT * FROM jobs WHERE done IS NULL AND created>? "
                         "AND (claimed IS NULL OR claimed<?) ORDER BY created LIMIT 1",
                         (now - 480, now - 240)).fetchone()
        if not row:
            return False
        db.execute("UPDATE jobs SET claimed=? WHERE id=?", (now, row["id"]))
    embeds = []
    try:
        cfg = store.get_settings()
        token = cfg.get("discord_token")
        clan = registered_clan(store, "discord", row["guild"])
        if not token or not clan:
            raise ValueError("El servidor dejó de estar vinculado o el bot no está configurado.")
        if row["action"] in player_verification.VERIFY_COMMANDS or row["action"] == "verificar":
            details = json.loads(row["payload"])
            if details["clan"] != clan:
                raise ValueError("El servidor cambió de clan.")
            result = player_verification.handle(store, "discord", details["actor"], row["action"],
                                                details["tag"], eligible={clan})
            message = result["reply"]
            if result.get("registered") and re.fullmatch(r"[0-9]{16,22}", details.get("member", "")):
                try:
                    add_member_role(store, token, row["guild"], details["member"])
                except (ValueError, requests.RequestException):
                    LOG.warning("No se pudo asignar el rol Miembro en Discord.")
        elif row["action"] == "eliminar-canales":
            message = cleanup_guild(token, row["guild"], store, row["app"], row["channel"])
        else:
            message = setup_guild(token, row["guild"], store)
    except ValueError as error:
        message = str(error) + " Podés ejecutar el comando de nuevo para completar lo pendiente."
    except requests.RequestException:
        message = "Discord no respondió. Podés ejecutar el comando de nuevo."
    except Exception as error:
        LOG.error("Error interno al procesar %s (%s).", row["action"], type(error).__name__)
        message = "Hubo un error interno al modificar la estructura. Revisá el worker y volvé a intentar."
    try:
        webhook = store.crypto.decrypt(row["token"]).decode()
        discord("", "PATCH", f"/webhooks/{row['app']}/{webhook}/messages/@original",
                {"content": message, "embeds": embeds, "allowed_mentions": {"parse": []}})
    except (ValueError, requests.RequestException, InvalidToken):
        LOG.warning("No se pudo publicar el resultado de /%s.", row["action"])
    with store.db(write=True) as db:
        db.execute("UPDATE jobs SET done=? WHERE id=?", (int(time.time()), row["id"]))
    return True


def discord_interaction(store, data, cfg):
    guild = data.get("guild_id", "")
    name = data["data"]["name"]
    if name not in COMMAND_NAMES or data["data"].get("type", 1) != 1:
        return interaction_message("Ese comando ya no está disponible. Consultá /ayuda.", private=True)
    options = {item["name"]: item["value"] for item in data["data"].get("options", []) if "value" in item}
    if name == "sugerencias_bot":
        sender = (data.get("member", {}).get("user") or data.get("user") or {}).get("id", "")
        if not isinstance(sender, str) or not re.fullmatch(r"[0-9]{16,22}", sender):
            return interaction_message("No pude identificar tu cuenta de Discord.", private=True)
        target, message = options.get("destino"), options.get("mensaje")
        if target not in ("clan", "bot") or not isinstance(message, str):
            return interaction_message("Elegí un destino y escribí tu sugerencia.", private=True)
        actor = player_verification.actor_id(store, "discord", sender)
        context = registered_clan(store, "discord", guild) if guild else None
        clan, player = suggestions.player_clan(store, "discord", actor, context)
        try:
            answer = suggestions.submit(store, "discord", actor, data.get("id"), target, message,
                                        clan=clan, player=player)
        except sqlite3.OperationalError:
            answer = "El bot está ocupado. Volvé a intentar en unos segundos."
        return interaction_message(answer, private=True)
    if not re.fullmatch(r"\d{16,22}", guild):
        return interaction_message("Usá este comando dentro de un servidor.", private=True)
    clan = registered_clan(store, "discord", guild)
    flags = int(data.get("member", {}).get("permissions", "0"))
    bot_flags = int(data.get("app_permissions", "0"))
    private = name in ADMIN_COMMANDS
    if private and not flags & (ADMIN | MANAGE_GUILD):
        answer = "Necesitás permiso para administrar el servidor."
    elif name == "vincular":
        answer = link_clan(store, options.get("codigo", ""), "discord", guild)
    elif name in SERVER_ACTIONS and clan:
        required = SERVER_ACTIONS[name]
        if options.get("confirmar") is not True:
            answer = "Ejecutá el comando con confirmar: Sí."
        elif not cfg.get("discord_token"):
            answer = "En desarrollo. Un desarrollador desactivó esta función temporalmente."
        elif not (bot_flags & ADMIN or bot_flags & required == required):
            answer = "Dale al bot permiso para gestionar canales."
            if name == "crear-servidor":
                answer += " También necesita gestionar roles."
        else:
            try:
                with store.db(write=True, timeout=0.75) as db:
                    now = int(time.time())
                    queued = db.execute("SELECT 1 FROM jobs WHERE guild=? AND done IS NULL AND created>?",
                                        (guild, now - 480)).fetchone()
                    if not queued:
                        created = db.execute(
                            "INSERT OR IGNORE INTO jobs(id,guild,token,app,created,action,channel) VALUES (?,?,?,?,?,?,?)",
                            (data["id"], guild, store.crypto.encrypt(data["token"].encode()),
                             data["application_id"], now, name,
                             data.get("channel_id") or (data.get("channel") or {}).get("id")))
                        if created.rowcount:
                            actor = str((data.get("member", {}).get("user") or {}).get("id", guild))
                            db.execute("INSERT INTO audit(at,actor,clan,action) VALUES (?,?,?,?)",
                                       (now, actor, clan, "solicitud " + name))
                            return {"type": 5, "data": {"flags": 64}}
                answer = "Ya hay una solicitud de estructura en curso o procesada para este servidor."
            except sqlite3.OperationalError:
                answer = "El bot está ocupado. Volvé a ejecutar el comando en unos segundos."
    elif name in player_verification.VERIFY_COMMANDS:
        if not clan:
            return interaction_message("Vinculá este servidor con un clan mediante /vincular.", private=True)
        sender = str((data.get("member", {}).get("user") or {}).get("id", ""))
        if not re.fullmatch(r"[0-9]{16,22}", sender):
            return interaction_message("No pude identificar tu cuenta de Discord.", private=True)
        payload = json.dumps({"actor": player_verification.actor_id(store, "discord", sender),
                              "tag": str(options.get("tag", ""))[:32], "clan": clan, "member": sender})
        try:
            with store.db(write=True, timeout=0.75) as db:
                db.execute("INSERT OR IGNORE INTO jobs(id,guild,token,app,created,action,payload) VALUES (?,?,?,?,?,?,?)",
                           (data["id"], guild, store.crypto.encrypt(data["token"].encode()),
                            data["application_id"], int(time.time()), name, payload))
            return {"type": 5, "data": {"flags": 64}}
        except sqlite3.OperationalError:
            return interaction_message("El bot está ocupado. Volvé a intentar.", private=True)
    elif name == "ayuda":
        answer = "**Comandos de Discord**\n" + "\n".join(
            f"`/{command['name']}` — {command['description']}"
            for command in COMMANDS if not command.get("default_member_permissions") or flags & (ADMIN | MANAGE_GUILD))
        answer += "\n\nUsá la opción **tipo** de /ranking para elegir la clasificación o /mazos para consultar las cartas de un integrante."
    elif not clan:
        answer = "Vinculá el servidor con el clan desde el lobby mediante /vincular."
        private = True
    elif name == "mazos":
        return deck_interaction(store, clan, options, cfg)
    else:
        metric = options.get("tipo", "") if name == "ranking" else ""
        target = None
        if name == "ranking":
            channel = data.get("channel_id") or (data.get("channel") or {}).get("id")
            with store.db() as db:
                channel_map = dict(db.execute("SELECT metric,channel FROM discord_ranking_channels WHERE guild=?",
                                              (guild,)))
            if not metric:
                metric = next((key for key, channel_id in channel_map.items() if channel_id == channel),
                              "copas-semanal")
            target = channel_map.get(metric)
        if target and target != channel:
            answer = f"Consultá **{METRICS[metric][0]}** en <#{target}> con **/ranking**."
            private = True
        else:
            answer = command_reply(store, clan, f"/{name} {metric}", platform="discord") or "Escribí /ayuda para ver los comandos."
    return interaction_message(answer, private=private, embed=name == "ayuda" or bool(clan and name in ("ranking", "clan")))


def deck_interaction(store, clan, options, config):
    try:
        player_tag = tag(options.get("jugador"))
    except ValueError as error:
        return interaction_message(str(error), private=True)
    metric = options.get("tipo") or "copas-semanal"
    selected = options.get("mazo", 1)
    if metric not in METRICS or type(selected) is not int or not 1 <= selected <= 4:
        return interaction_message("Elegí un ranking y un número de mazo válidos.", private=True)
    with store.db() as db:
        player = db.execute("SELECT tag,name FROM members WHERE clan=? AND tag=? AND present=1", (clan, player_tag)).fetchone()
        if not player:
            return interaction_message("No encontré ese jugador en el plantel del clan vinculado a este servidor.", private=True)
        player = dict(player)
        add_podium_decks(db, clan, metric, datetime.now(TZ).date(), [player], all_players=True)
    decks = player["podium_decks"]
    if len(decks) < selected:
        return interaction_message(f"Hay {len(decks)} mazos registrados para ese jugador y ranking.", private=True)
    deck = decks[selected - 1]
    url = game_deck_url(deck["cards"])
    origin = share_origin(config.get("public_url") or store.get_settings().get("public_url"))
    embeds = [{"title": f"{player['name']} · Mazo {selected} de {len(decks)}",
               "description": f"{METRICS[metric][0]} · {deck['uses']} usos registrados" +
               (f"\n[Copiar en Clash Royale]({url})" if url else ""), "color": 0x7561DA}]
    for card in deck["cards"]:
        display = {"title": card["name"], "color": 0x7561DA}
        image = card["image"]
        if not image and origin:
            asset = Path(__file__).with_name("static") / "images" / "card-catalog" / f"{card['id']}.png"
            if asset.is_file():
                image = f"{origin}/m/assets/images/card-catalog/{card['id']}.png"
        if image:
            display["thumbnail"] = {"url": image}
        embeds.append(display)
    return {"type": 4, "data": {"embeds": embeds, "flags": 0, "allowed_mentions": {"parse": []}}}


def interaction_message(content, private=False, embed=False):
    data = {"flags": 64 if private else 0, "allowed_mentions": {"parse": []}}
    if embed:
        data["embeds"] = [{"description": content, "color": 0x7561DA}]
    else:
        data["content"] = content[:1950]
    return {"type": 4, "data": data}
