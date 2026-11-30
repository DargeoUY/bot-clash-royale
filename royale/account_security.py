"""Proof of deck control, idle sessions and account recovery."""
import hashlib
import hmac
import json
import re
import secrets
import time

from .card_catalog import shown_name

SCHEMA = """
CREATE TABLE IF NOT EXISTS deck_proofs (
    id TEXT PRIMARY KEY, clan TEXT NOT NULL, player TEXT NOT NULL, cards TEXT NOT NULL,
    expires INTEGER NOT NULL, verified INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS browser_sessions (
    id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    touched INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS recovery_phones (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, phone TEXT NOT NULL, suffix TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS whatsapp_web_links (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    code TEXT UNIQUE NOT NULL, phone TEXT NOT NULL, suffix TEXT NOT NULL,
    clan TEXT NOT NULL, player TEXT NOT NULL, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS recovery_attempts (
    code TEXT PRIMARY KEY, user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    version INTEGER, expires INTEGER NOT NULL, approved INTEGER NOT NULL DEFAULT 0
);
"""
IDLE_SECONDS = 300


def deck_ids(profile):
    deck = profile.get("currentDeck")
    if not isinstance(deck, list):
        raise ValueError("Clash Royale todavía no mostró el mazo activo. Volvé a intentar.")
    cards = {entry.get("id") for entry in deck if isinstance(entry, dict) and type(entry.get("id")) is int}
    if not cards:
        raise ValueError("Seleccioná un mazo activo con cartas en Clash Royale y volvé a intentar.")
    return cards


def create_proof(db, clan, player, profile, now):
    active = deck_ids(profile)
    collection = {card["id"] for card in profile.get("cards") or []
                  if isinstance(card, dict) and type(card.get("id")) is int}
    options = sorted((collection - active) & {row[0] for row in db.execute("SELECT id FROM card_catalog")})
    if len(options) < 4:
        raise ValueError("No encontramos cuatro cartas de tu colección para verificar el mazo.")
    cards = secrets.SystemRandom().sample(options, 4)
    token = secrets.token_urlsafe(24)
    db.execute("DELETE FROM deck_proofs WHERE expires<=?", (now,))
    db.execute("INSERT INTO deck_proofs VALUES (?,?,?,?,?,0)", (token, clan, player, json.dumps(cards), now + 900))
    return token


def proof_cards(db, proof):
    cards = json.loads(proof["cards"])
    rows = {row["id"]: row for row in db.execute("SELECT * FROM card_catalog WHERE id IN (?,?,?,?)", cards)}
    return [shown_name(rows[card]) for card in cards]


def consume_proof(db, identity, clan, player, profile, now):
    proof = db.execute("""DELETE FROM deck_proofs WHERE id=? AND clan=? AND player=?
        AND expires>? AND verified>=? RETURNING cards""", (identity, clan, player, now, now-90)).fetchone()
    if not proof or not set(json.loads(proof["cards"])) <= deck_ids(profile):
        raise ValueError("Verificá las cuatro cartas de tu mazo antes de vincular el jugador.")


def phone_hash(secret, number):
    return hmac.new(secret.encode(), f"wa:phone:{number}".encode(), hashlib.sha256).hexdigest()


def phone_number(raw):
    value = re.sub(r"[ ()-]", "", raw.strip())
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", value):
        raise ValueError("Ingresá el número con + y el código de país, por ejemplo +598 seguido de tu número.")
    return value[1:]


def approve_whatsapp(store, clan, phone, code, groups):
    if not phone or not re.fullmatch(r"[A-Za-z0-9_-]{24}", code):
        return False
    with store.db(write=True) as db:
        binding = db.execute("SELECT wa_group FROM clans WHERE tag=?", (clan,)).fetchone()
        if not binding or not binding["wa_group"] or binding["wa_group"] not in groups:
            return False
        result = db.execute("""
            UPDATE recovery_attempts AS r SET approved=1 WHERE r.code=? AND r.expires>? AND EXISTS (
                SELECT 1 FROM web_profiles p JOIN users u ON u.id=p.user_id
                JOIN recovery_phones f ON f.user_id=p.user_id
                JOIN wa_players w ON w.clan=p.clan AND w.player=p.player AND w.phone=f.phone
                JOIN clans c ON c.tag=w.clan AND c.wa_enabled=1 AND c.wa_group IS NOT NULL
                JOIN members m ON m.clan=w.clan AND m.tag=w.player AND m.present=1
                WHERE p.user_id=r.user_id AND u.version=r.version AND p.blocked=0 AND p.clan=? AND f.phone=?
            )""", (code, int(time.time()), clan, phone))
        return result.rowcount == 1


def confirm_whatsapp_link(store, phone, code, clans):
    if not phone or not re.fullmatch(r"[A-Za-z0-9_-]{24}", code):
        return False
    with store.db(write=True) as db:
        proof = db.execute("""SELECT l.* FROM whatsapp_web_links l JOIN web_profiles p ON p.user_id=l.user_id
            JOIN clans c ON c.tag=l.clan AND c.wa_enabled=1
            WHERE l.phone=? AND l.code=? AND l.expires>? AND p.clan=l.clan AND p.player=l.player AND p.blocked=0""",
            (phone, code, int(time.time()))).fetchone()
        if not proof or proof["clan"] not in clans:
            return False
        previous = db.execute("SELECT player FROM wa_players WHERE clan=? AND phone=?",
                              (proof["clan"], phone)).fetchone()
        if previous and previous["player"] != proof["player"]:
            return False
        db.execute("""INSERT INTO wa_players(clan,player,phone) VALUES (?,?,?)
            ON CONFLICT(clan,player) DO UPDATE SET phone=excluded.phone,
            lid=CASE WHEN wa_players.phone=excluded.phone THEN wa_players.lid ELSE NULL END""",
            (proof["clan"], proof["player"], phone))
        db.execute("INSERT OR REPLACE INTO recovery_phones VALUES (?,?,?)", (proof["user_id"], phone, proof["suffix"]))
        db.execute("DELETE FROM recovery_attempts WHERE user_id=?", (proof["user_id"],))
        db.execute("DELETE FROM whatsapp_web_links WHERE user_id=?", (proof["user_id"],))
        return True
