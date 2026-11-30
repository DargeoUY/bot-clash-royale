"""A single clan per web account and clan-scoped delegated permissions."""

import json

SCHEMA = """
CREATE TABLE IF NOT EXISTS web_profiles (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    player TEXT UNIQUE,
    clan TEXT REFERENCES clans(tag) ON DELETE SET NULL,
    blocked INTEGER NOT NULL DEFAULT 0 CHECK(blocked IN (0,1))
);
CREATE TABLE IF NOT EXISTS web_veterans (
    clan TEXT REFERENCES clans(tag) ON DELETE CASCADE,
    user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    PRIMARY KEY(clan,user_id)
);
CREATE TABLE IF NOT EXISTS web_community (
    clan TEXT PRIMARY KEY REFERENCES clans(tag) ON DELETE CASCADE,
    discord TEXT NOT NULL, telegram TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS web_permissions (
    clan TEXT NOT NULL REFERENCES clans(tag) ON DELETE CASCADE,
    subject TEXT NOT NULL,
    settings TEXT NOT NULL,
    PRIMARY KEY(clan,subject)
);
"""

LABELS = {
    "activity": "Consultar actividad por jugador", "rankings": "Consultar rankings y mazos",
    "missions": "Consultar misiones", "launch": "Ejecutar misiones indicadas",
    "points": "Configurar puntos de participación", "alerts": "Gestionar avisos y premios",
    "audit": "Consultar el registro del clan",
}
PLAYER_KEYS = ("activity", "rankings", "missions")
DEFAULT_PLAYER = dict.fromkeys(PLAYER_KEYS, True)
DEFAULT_COLEADER = {**DEFAULT_PLAYER, "launch": True}


def context(db, user):
    profile = db.execute("SELECT * FROM web_profiles WHERE user_id=?", (user["id"],)).fetchone()
    if profile:
        return dict(profile)
    if user["super"]:
        return None
    # Legacy accounts retain one existing assignment until they link a player from Mi cuenta.
    clan = db.execute("""
        SELECT clan FROM access WHERE user_id=? ORDER BY CASE role WHEN 'lider' THEN 0 ELSE 1 END,clan LIMIT 1
    """, (user["id"],)).fetchone()
    if not clan:
        clan = db.execute("SELECT clan FROM followed_clans WHERE user_id=? ORDER BY clan LIMIT 1", (user["id"],)).fetchone()
    return {"player": None, "clan": clan["clan"] if clan else None, "blocked": 0}


def permissions(db, clan, user_id, role, superuser=False):
    if superuser or role == "lider":
        return dict.fromkeys(LABELS, True)
    veteran = role is None and db.execute("SELECT 1 FROM web_veterans WHERE clan=? AND user_id=?", (clan, user_id)).fetchone()
    if veteran:
        return {**DEFAULT_PLAYER, **load(db, clan, "players"), **load(db, clan, f"vet:{user_id}")}
    subject = ("co:" if role == "sublider" else "player:") + str(user_id)
    baseline = DEFAULT_COLEADER if role == "sublider" else {**DEFAULT_PLAYER, **load(db, clan, "players")}
    return {**baseline, **load(db, clan, subject)}


def load_for_veteran(store, clan, person):
    if not person:
        return {}
    with store.db() as db:
        return {**DEFAULT_PLAYER, **load(db, clan, "players"), **load(db, clan, f"vet:{person['id']}")}


def load(db, clan, subject):
    row = db.execute("SELECT settings FROM web_permissions WHERE clan=? AND subject=?", (clan, subject)).fetchone()
    return json.loads(row["settings"]) if row else {}


def save(db, clan, subject, config):
    db.execute("""INSERT INTO web_permissions VALUES (?,?,?)
        ON CONFLICT(clan,subject) DO UPDATE SET settings=excluded.settings""",
        (clan, subject, json.dumps(config, sort_keys=True)))
