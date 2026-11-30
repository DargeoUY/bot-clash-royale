"""Register a player tag in the clan linked to the conversation."""

import hashlib
import hmac
import os
import sqlite3
import time
from functools import lru_cache
from urllib.parse import quote

import requests

from .rankings import tag
from .sync import ClashAPI, Deferred

VERIFY_COMMANDS = {"registrar"}
ALREADY_REGISTERED = "Ya tenés un registro de WhatsApp. Escribime !ingresar para gestionar el acceso a tu clan."


def web_registration(store):
    origin = store.get_settings().get("public_url", "")
    return ("Creá tu cuenta y verificá tu mazo en " + origin.rstrip("/") + "/registro"
            if origin else "Creá tu cuenta desde el panel web de ClashBot. Pedile el enlace a tu líder.")


def actor_id(store, platform, sender):
    return hmac.new(store.identity_key, f"player-proof:{platform}:{sender}".encode(), hashlib.sha256).hexdigest()


@lru_cache(maxsize=4)
def lookup_api(store):
    return ClashAPI((), 1, os.getenv("ROYALE_API_BASE", "https://api.clashroyale.com/v1"), timeout=(1.5, 3))


def player_profile(store, player):
    settings = store.get_settings()
    tokens = (settings.get("royale_key", ""), *(secret for _, secret in store.get_royale_keys()))
    api = lookup_api(store)
    api.configure(tokens, int(settings.get("royale_rate") or 3))
    try:
        profile = api.get("/players/" + quote(player, safe=""), time.monotonic() + 3)
    except requests.HTTPError as error:
        if error.response is not None and error.response.status_code == 404:
            raise ValueError("No encontré ese jugador. Copiá el tag desde tu perfil de Clash Royale.") from None
        raise ValueError("No pude consultar Clash Royale. Probá nuevamente en unos minutos.") from None
    except (Deferred, requests.RequestException, ValueError):
        raise ValueError("No pude consultar Clash Royale. Probá nuevamente en unos minutos.") from None
    if not isinstance(profile, dict) or profile.get("tag") != player:
        raise ValueError("Clash Royale no devolvió un perfil válido. Volvé a intentar.")
    return profile


def _throttle(db, platform, actor, now):
    key = f"player-registration:{platform}:{actor}"
    result = db.execute(
        "INSERT INTO login_limits VALUES (?,1,?) ON CONFLICT(scope) DO UPDATE SET "
        "count=CASE WHEN expires<=? THEN 1 ELSE count+1 END, "
        "expires=CASE WHEN expires<=? THEN excluded.expires ELSE expires END WHERE expires<=? OR count<6",
        (key, now + 60, now, now, now),
    )
    if not result.rowcount:
        raise ValueError("Hiciste varias intentos de registro seguidas. Volvé a intentar en un minuto.")


def _require_whatsapp_selection(db, clan, phone, lid):
    if not clan or not db.execute("""
        SELECT 1 FROM wa_join WHERE clan=? AND chosen=1 AND expires>?
          AND (phone=? OR (lid=? AND (phone IS NULL OR ? IS NULL)))
    """, (clan, int(time.time()), phone, lid, phone)).fetchone():
        raise ValueError("Para seguir, primero inscribite en un clan con !ingresar y elegí el que querés.")


def handle(store, platform, actor, command, payload, *, eligible=None, alternate=None, whatsapp_peers=(),
           whatsapp_selection=None):
    if command != "registrar":
        return {"reply": "Para empezar, enviá el código que aparece debajo de tu nombre en Clash Royale."}
    if not isinstance(payload, str) or not payload.strip().startswith("#"):
        return {"reply": "Copiá el código de tu perfil de Clash Royale y enviámelo con el #."}
    try:
        player = tag(payload)
        now = int(time.time())
        phone = actor if actor != alternate else None
        with store.db(write=True) as db:
            if platform == "whatsapp":
                _require_whatsapp_selection(db, whatsapp_selection, phone, alternate)
            _throttle(db, platform, actor, now)
        profile = player_profile(store, player)
        clan = (profile.get("clan") or {}).get("tag")
        condition = {"whatsapp": "wa_enabled=1", "discord": "discord IS NOT NULL",
                     "telegram": "telegram IS NOT NULL"}[platform]
        with store.db(write=True) as db:
            allowed = db.execute(f"SELECT 1 FROM clans WHERE tag=? AND {condition}", (clan,)).fetchone()
            if (not allowed or (eligible is not None and clan not in eligible)
                    or (platform == "whatsapp" and clan != whatsapp_selection)):
                return {"reply": "No pude completar el registro con ese tag. Revisá que lo hayas copiado bien o pedile ayuda al líder."}
            if platform == "whatsapp":
                _require_whatsapp_selection(db, whatsapp_selection, phone, alternate)
                if whatsapp_peers:
                    slots = ",".join("?" for _ in whatsapp_peers)
                    bindings = db.execute(f"""
                        SELECT clan,player FROM wa_players WHERE clan IN ({slots})
                        AND (phone=? OR (lid=? AND (phone IS NULL OR ? IS NULL)))
                    """, (*whatsapp_peers, phone, alternate, phone)).fetchall()
                    if any(row["clan"] == clan for row in bindings):
                        return {"reply": ALREADY_REGISTERED}
                    if bindings and all(row["player"] != player for row in bindings):
                        raise ValueError("Para migrar, mandame el tag del perfil que ya tenías vinculado.")
                existing = db.execute("""
                    SELECT player,phone,lid FROM wa_players WHERE clan=?
                    AND (player=? OR phone=? OR lid=?)
                """, (clan, player, phone, alternate)).fetchall()
                if any(row["player"] != player or not (
                        (phone and row["phone"] == phone) or
                        (alternate and row["lid"] == alternate and (not row["phone"] or not phone))
                ) for row in existing):
                    raise ValueError("Ya hay un vínculo para ese jugador o número. Pedile al líder que lo revise.")
                db.execute("""
                    INSERT INTO wa_players(clan,player,phone,lid) VALUES (?,?,?,?)
                    ON CONFLICT(clan,player) DO UPDATE SET
                      phone=COALESCE(excluded.phone,phone), lid=COALESCE(excluded.lid,lid)
                """, (clan, player, phone, alternate))
            existing = db.execute("""
                SELECT actor,player FROM player_verified WHERE platform=? AND clan=? AND (actor=? OR player=?)
            """, (platform, clan, actor, player)).fetchall()
            if platform != "whatsapp" and any(
                    row["actor"] != actor or row["player"] != player for row in existing):
                raise ValueError("Ya hay un vínculo para ese jugador o cuenta. Pedile al líder que lo revise.")
            if platform == "whatsapp":
                db.execute("DELETE FROM player_verified WHERE platform=? AND clan=? AND player=? AND actor!=?",
                           (platform, clan, player, actor))
            # The live profile is authoritative. Retire old bindings without removing their history.
            db.execute("DELETE FROM wa_players WHERE player=? AND clan!=?", (player, clan))
            db.execute("DELETE FROM player_verified WHERE player=? AND clan!=?", (player, clan))
            db.execute("UPDATE members SET present=0 WHERE tag=? AND clan!=? AND present=1", (player, clan))
            db.execute("INSERT OR IGNORE INTO player_verified VALUES (?,?,?,?,?)",
                       (platform, actor, player, clan, now))
            if platform == "whatsapp":
                db.execute("DELETE FROM wa_join WHERE clan=? AND (phone=? OR (lid=? AND (phone IS NULL OR ? IS NULL)))",
                           (clan, phone, alternate, phone))
    except ValueError as error:
        return {"reply": str(error)}
    except sqlite3.IntegrityError:
        return {"reply": "Ya hay un vínculo para ese jugador o cuenta. Pedile al líder que lo revise."}
    return {"reply": f"¡Listo! Tu registro quedó completo para {player}.", "registered": True}
