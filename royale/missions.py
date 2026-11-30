"""Daily clan missions and their durable announcement queue."""

import hashlib
import json
import logging
import secrets
import time
import unicodedata
from datetime import datetime, timedelta

from .backups import safe_name
from .rankings import TZ, midnight, oldest_day

SCHEMA = """
CREATE TABLE IF NOT EXISTS mission_config (
    clan TEXT PRIMARY KEY REFERENCES clans(tag) ON DELETE CASCADE,
    enabled INTEGER NOT NULL, goal INTEGER NOT NULL, points INTEGER NOT NULL,
    telegram INTEGER NOT NULL, whatsapp INTEGER NOT NULL, discord_guild TEXT, discord_channel TEXT
);
CREATE TABLE IF NOT EXISTS mission_selection (
    clan TEXT PRIMARY KEY REFERENCES clans(tag) ON DELETE CASCADE,
    mode TEXT NOT NULL CHECK(mode IN ('fixed','random')),
    fixed TEXT, pool TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mission_delegations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    clan TEXT NOT NULL REFERENCES clans(tag) ON DELETE CASCADE,
    day TEXT NOT NULL, template TEXT NOT NULL, UNIQUE(clan,day)
);
CREATE TABLE IF NOT EXISTS mission_days (
    clan TEXT REFERENCES clans(tag) ON DELETE CASCADE, day TEXT, template TEXT NOT NULL,
    goal INTEGER NOT NULL, points INTEGER NOT NULL, closed INTEGER NOT NULL DEFAULT 0,
    last_notice TEXT, PRIMARY KEY(clan,day)
);
CREATE TABLE IF NOT EXISTS mission_completions (
    clan TEXT, day TEXT, tag TEXT, name TEXT NOT NULL, points INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(clan,day,tag), FOREIGN KEY(clan,day) REFERENCES mission_days(clan,day) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS mission_outbox (
    id INTEGER PRIMARY KEY, clan TEXT, day TEXT, platform TEXT, slot TEXT, destination TEXT NOT NULL,
    body TEXT NOT NULL, expires INTEGER NOT NULL, available INTEGER NOT NULL,
    lease TEXT, sent INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(clan,day) REFERENCES mission_days(clan,day) ON DELETE CASCADE,
    UNIQUE(clan,day,platform,slot)
);
CREATE INDEX IF NOT EXISTS mission_delivery ON mission_outbox(platform,sent,available);
"""
DEFAULTS = dict(enabled=0, goal=3, points=10, telegram=0, whatsapp=0, discord_channel=None)
# Keep slugs and thresholds stable for missions already published.
TEMPLATES = {
    "donar-4": ("Primeras donaciones", 4, 0, 0, 0),
    "donar-8": ("Mano amiga", 8, 0, 0, 0),
    "donar-12": ("Día de donaciones", 12, 0, 0, 0),
    "donar-16": ("Apoyo al clan", 16, 0, 0, 0),
    "copas-20": ("Camino a la cima", 0, 20, 0, 0),
    "copas-40": ("Escalada de copas", 0, 40, 0, 0),
    "copas-60": ("Día de copas", 0, 60, 0, 0),
    "copas-80": ("Victoria tras victoria", 0, 80, 0, 0),
    "rio-1": ("Al río", 0, 0, 1, 0),
    "rio-2": ("Dos batallas del río", 0, 0, 2, 0),
    "mazo-1": ("Mazo a punto", 0, 0, 0, 1),
    "mazo-2": ("Doble mazo", 0, 0, 0, 2),
    "mixta-1": ("Donaciones y copas", 4, 20, 0, 0),
    "mixta-2": ("Ayuda y ascenso", 8, 40, 0, 0),
    "mixta-3": ("Del clan al río", 4, 0, 1, 0),
    "mixta-4": ("Donaciones y mazo", 8, 0, 0, 1),
}
ACTIONS = ("cartas donadas", "copas ganadas en Camino de Trofeos", "batallas del río", "mazos de guerra usados")
LOG = logging.getLogger(__name__)


def targets(config):
    result = {}
    if config["discord_channel"] and config["discord_guild"] == config["discord"]:
        result["discord"] = config["discord_channel"]
    if config["telegram_missions"] and config["telegram"]:
        result["telegram"] = config["telegram"]
    if config["whatsapp_missions"] and config["wa_enabled"] and config["wa_group"]:
        result["whatsapp"] = config["wa_group"]
    return result


CONFIG_QUERY = """
    SELECT c.*, m.enabled,m.goal,m.points,m.telegram AS telegram_missions,
           m.whatsapp AS whatsapp_missions,m.discord_guild,m.discord_channel
    FROM mission_config m JOIN clans c ON c.tag=m.clan WHERE m.enabled=1
"""


def selection(db, clan):
    row = db.execute("SELECT mode,fixed,pool FROM mission_selection WHERE clan=?", (clan,)).fetchone()
    if row is None:
        return {"mode": "random", "fixed": None, "pool": list(TEMPLATES)}
    try:
        pool = json.loads(row["pool"])
    except (TypeError, ValueError):
        pool = None
    if not isinstance(pool, list):
        pool = list(TEMPLATES)
    fixed = row["fixed"] if row["fixed"] in TEMPLATES else None
    return {"mode": "fixed" if row["mode"] == "fixed" and fixed else "random", "fixed": fixed,
            "pool": [slug for slug in pool if isinstance(slug, str) and slug in TEMPLATES]}


def requirements_text(template):
    return " y ".join(f"{amount} {action}" for amount, action in zip(template[1:], ACTIONS) if amount)


def instructions(template):
    _, donations, trophies, battles, decks = template
    steps = []
    if donations:
        steps.append(f"Doná {donations} cartas atendiendo las solicitudes de tus compañeros en el chat del clan. Se cuentan las cartas que entregás.")
    if trophies:
        steps.append(f"Ganá {trophies} copas en Camino de Trofeos. El bot suma las copas de tus victorias registradas.")
    if battles:
        action = "Jugá 1 batalla del río" if battles == 1 else f"Jugá {battles} batallas del río"
        steps.append(action + " en Guerra de Clanes. Se cuentan combates PvP, duelos y ataques a barcos, incluso si perdés.")
    if decks:
        action = "Usá 1 mazo de guerra" if decks == 1 else f"Usá {decks} mazos de guerra"
        steps.append(action + " para combatir en Guerra de Clanes. Cada mazo usado en combate suma al objetivo.")
    return steps


def open_mission(db, config, day, *, delegation_id=None):
    clan = config["tag"]
    day_key = day.isoformat()
    if db.execute("SELECT 1 FROM mission_days WHERE clan=? AND day=?", (clan, day_key)).fetchone():
        return
    delegated = db.execute("SELECT id,template FROM mission_delegations WHERE clan=? AND day=?", (clan, day_key)).fetchone()
    if delegation_id != (delegated["id"] if delegated else None):
        return
    war = db.execute("""
        SELECT 1 FROM participation_daily WHERE clan=? AND day=? AND war_observed=1 LIMIT 1
    """, (clan, day_key)).fetchone()
    choice = {"mode": "fixed", "fixed": delegated["template"]} if delegated else selection(db, clan)
    candidates = [choice["fixed"]] if choice["mode"] == "fixed" else choice["pool"]
    eligible = [slug for slug in candidates if slug in TEMPLATES and (war or not any(TEMPLATES[slug][3:]))]
    if not eligible:
        return
    if choice["mode"] == "random":
        previous = db.execute("""
            SELECT template FROM mission_days WHERE clan=? AND day<? ORDER BY day DESC LIMIT 1
        """, (clan, day_key)).fetchone()
        if previous and len(eligible) > 1 and previous["template"] in eligible:
            eligible.remove(previous["template"])
    index = int.from_bytes(hashlib.sha256(f"{clan}:{day}".encode()).digest()[:8], "big")
    return db.execute("""
        INSERT INTO mission_days(clan,day,template,goal,points,progress_reward) VALUES (?,?,?,?,?,1) RETURNING *
    """, (clan, day_key, eligible[index % len(eligible)], config["goal"], config["points"])).fetchone()


def mission_progress(db, mission):
    day = datetime.fromisoformat(mission["day"]).date()
    start, stop = midnight(day), midnight(day + timedelta(days=1))
    template = TEMPLATES.get(mission["template"])
    if template is None:
        return []
    _, *targets = template
    metrics = ("donations", "trophies", "river", "decks")
    rows = db.execute("""
        WITH results AS (
            SELECT tag,SUM(trophies) AS trophies,SUM(river) AS river
            FROM battles WHERE clan=? AND played>=? AND played<? GROUP BY tag
        )
        SELECT m.tag,m.name,COALESCE(p.donations,0) AS donations,COALESCE(b.trophies,0) AS trophies,
               COALESCE(b.river,0) AS river,COALESCE(p.decks,0) AS decks,
               COALESCE(f.points,0) AS points, f.tag IS NOT NULL AS recorded
        FROM members m
        LEFT JOIN participation_daily p ON p.clan=m.clan AND p.tag=m.tag AND p.day=?
        LEFT JOIN results b ON b.tag=m.tag
        LEFT JOIN mission_completions f ON f.clan=m.clan AND f.tag=m.tag AND f.day=?
        WHERE m.clan=? AND m.joined<? AND (m.present=1 OR p.tag IS NOT NULL OR b.tag IS NOT NULL)
        ORDER BY m.name COLLATE NOCASE,m.tag
    """, (mission["clan"], start, stop, mission["day"], mission["day"], mission["clan"], stop)).fetchall()
    return [dict(row,
                 goals=[(label, min(row[key], target), target)
                        for key, label, target in zip(metrics, ACTIONS, targets) if target],
                 qualifies=all(row[key] >= target for key, target in zip(metrics, targets)),
                 started=any(row[key] for key, target in zip(metrics, targets) if target))
            for row in rows]


def award(db, mission):
    _, donations, trophies, river, decks = TEMPLATES[mission["template"]]
    qualified = [player for player in mission_progress(db, mission) if player["qualifies"]]
    base_points = mission["points"] if mission["progress_reward"] else 0
    db.executemany("INSERT OR IGNORE INTO mission_completions(clan,day,tag,name,points) VALUES (?,?,?,?,?)",
                   [(mission["clan"], mission["day"], player["tag"], player["name"], base_points) for player in qualified])
    completed = db.execute("""
        SELECT tag,name FROM mission_completions WHERE clan=? AND day=? ORDER BY name COLLATE NOCASE,tag
    """, (mission["clan"], mission["day"])).fetchall()
    if len(completed) >= mission["goal"] and mission["progress_reward"]:
        thresholds = [(metric, count) for metric, count in
                      (("donations", donations), ("trophies", trophies), ("river", river), ("decks", decks)) if count]
        bonuses = []
        for player in qualified:
            blocks = min(5, *(player[metric] // count for metric, count in thresholds))
            extra = (base_points * blocks + 4) // 5
            bonuses.append((base_points + extra, mission["clan"], mission["day"], player["tag"]))
        db.executemany("UPDATE mission_completions SET points=MAX(points,?) WHERE clan=? AND day=? AND tag=?", bonuses)
    elif len(completed) >= mission["goal"]:
        db.execute("""
            UPDATE mission_completions SET points=? WHERE clan=? AND day=? AND points=0
        """, (mission["points"], mission["clan"], mission["day"]))
    return completed


PROGRESS_REWARD_HELP = (
    "Si el clan alcanza la meta, cada jugador que cumplió gana un 20% extra por cada objetivo completo "
    "equivalente, con un máximo de 100%. En las misiones mixtas cuenta el componente menos avanzado. "
    "El extra se redondea hacia arriba."
)


def announcement(mission, completed, heading):
    template = TEMPLATES[mission["template"]]
    title = template[0]
    date = datetime.fromisoformat(mission["day"]).strftime("%d/%m")
    tasks = requirements_text(template)

    def player_name(player):
        name = safe_name(player["name"])
        name = "".join(ch for ch in name if not unicodedata.category(ch).startswith("C") and ch not in "*_~`|<>[]()\\")
        return (" ".join(name.split()) or player["tag"])[:22]

    max_names = 25 if heading == "Misión del día" else 54
    names = ", ".join(player_name(player) for player in completed[:max_names]) or "Todavía nadie."
    if len(completed) > max_names:
        names += f" y {len(completed) - max_names} más."
    achieved = len(completed) >= mission["goal"]
    progress = "Bono acreditado." if achieved else "Bono pendiente de la meta grupal."
    if heading == "Resultado" and not achieved:
        progress = "El clan no alcanzó la meta grupal."
    header = f"🎯 {heading} · {date}\n{title}"
    if mission["progress_reward"]:
        reward = (f"Premio · {mission['points']} puntos base en Participación semanal y mensual "
                  "para cada jugador que cumpla. " + PROGRESS_REWARD_HELP)
        if heading != "Misión del día":
            status = "Extra habilitado." if achieved else "Puntos base acreditados a quienes cumplieron."
            return (f"{header}\nObjetivo por jugador · {tasks}\nMeta del clan · "
                    f"{len(completed)}/{mission['goal']} jugadores\n{reward}\n{status}\nYa cumplieron · {names}")
    else:
        reward = (f"Premio · +{mission['points']} puntos en Participación semanal y mensual para cada jugador que cumpla, "
                  f"si se alcanza la meta del clan. {progress}")
    if heading == "Misión del día":
        actions = instructions(template)
        steps = "\n".join(f"• {step}" for step in actions)
        combined = "\nCumplí todos los objetivos." if len(actions) > 1 else ""
        return (f"{header}\n\nCómo participar\n{steps}{combined}\n"
                "El bot cuenta la actividad de hoy hasta la medianoche, hora de Uruguay.\n\n"
                f"Meta del clan · {len(completed)}/{mission['goal']} jugadores\n"
                f"{reward}\n"
                f"Ya cumplieron · {names}")
    return (f"{header}\n"
            f"Objetivo por jugador · {tasks}\n"
            f"Meta del clan · {len(completed)}/{mission['goal']} jugadores\n"
            f"+{mission['points']} puntos por jugador que cumpla si el clan alcanza la meta. {progress}\n"
            f"Ya cumplieron · {names}\nLos puntos entran en Participación semanal y mensual.")


def notify(db, mission, config, completed, slot, heading, stamp):
    signature = ",".join(sorted(player["tag"] for player in completed))
    if mission["last_notice"] == signature and not (slot == "cierre" and 0 < len(completed) < mission["goal"]):
        return
    destinations = targets(config)
    if not destinations:
        return
    next_midnight = midnight(datetime.fromisoformat(mission["day"]).date() + timedelta(days=1))
    expires = stamp + 8 * 3600 if slot == "cierre" else min(stamp + 8 * 3600, next_midnight)
    db.executemany("""
        INSERT OR IGNORE INTO mission_outbox(clan,day,platform,slot,destination,body,available,expires)
        VALUES (?,?,?,?,?,?,?,?)
    """, [(mission["clan"], mission["day"], platform, slot, destination,
           announcement(mission, completed, heading), stamp, expires)
          for platform, destination in destinations.items()])
    db.execute("UPDATE mission_days SET last_notice=? WHERE clan=? AND day=?",
               (signature, mission["clan"], mission["day"]))


def evaluate(store, now=None):
    now = (now or datetime.now(TZ)).astimezone(TZ)
    day, stamp = now.date(), int(now.timestamp())
    with store.db() as db:
        clans = [row["tag"] for row in db.execute(CONFIG_QUERY)]
    for clan in clans:
        with store.db(write=True) as db:
            config = db.execute(CONFIG_QUERY + " AND c.tag=?", (clan,)).fetchone()
            if not config:
                continue
            if now.hour >= 8:
                open_mission(db, config, day)
            for mission in db.execute("""
                SELECT * FROM mission_days WHERE clan=? AND closed=0 AND day<=? ORDER BY day
            """, (clan, day.isoformat())).fetchall():
                if mission["template"] not in TEMPLATES:
                    continue
                completed = award(db, mission)
                if mission["day"] < day.isoformat():
                    if now.hour >= 8 or mission["day"] < (day - timedelta(days=1)).isoformat():
                        if mission["day"] == (day - timedelta(days=1)).isoformat():
                            notify(db, mission, config, completed, "cierre", "Resultado", stamp)
                        db.execute("UPDATE mission_days SET closed=1 WHERE clan=? AND day=?", (clan, mission["day"]))
                elif mission["last_notice"] is None:
                    notify(db, mission, config, completed, "apertura", "Misión del día", stamp)
                elif now.hour >= 14:
                    slot = "tarde" if now.hour < 21 else "noche"
                    if not db.execute("SELECT 1 FROM mission_outbox WHERE clan=? AND day=? AND slot=? LIMIT 1",
                                      (clan, mission["day"], slot)).fetchone():
                        notify(db, mission, config, completed, slot, "Avance de la misión", stamp)
    with store.db(write=True) as db:
        db.execute("DELETE FROM mission_outbox WHERE day<?", ((day - timedelta(days=1)).isoformat(),))
        db.execute("DELETE FROM mission_days WHERE day<?", (oldest_day(day).isoformat(),))
        db.execute("DELETE FROM mission_delegations WHERE day<?", (oldest_day(day).isoformat(),))


def claim(store, platforms, *, clan=None, generation=None):
    now = int(time.time())
    marks = ",".join("?" for _ in platforms)
    with store.db(write=True) as db:
        filter_clause = " AND o.clan=?" if clan else ""
        candidates = db.execute(f"""
            SELECT o.* FROM mission_outbox o
            WHERE o.platform IN ({marks}) AND o.sent=0 AND o.available<=? AND o.expires>?
            {filter_clause} ORDER BY o.id LIMIT 30
        """, (*platforms, now, now, *((clan,) if clan else ()))).fetchall()
        for job in candidates:
            config = db.execute(CONFIG_QUERY + " AND c.tag=?", (job["clan"],)).fetchone()
            if not config or targets(config).get(job["platform"]) != job["destination"]:
                db.execute("UPDATE mission_outbox SET sent=-1 WHERE id=?", (job["id"],))
                continue
            if clan and config["wa_generation"] != generation:
                return None
            lease = secrets.token_urlsafe(18)
            db.execute("UPDATE mission_outbox SET available=?,lease=? WHERE id=?", (now + 180, lease, job["id"]))
            return dict(job, lease=lease)
    return None


def finish(store, job_id, lease, success, *, clan=None, platform=None):
    with store.db(write=True) as db:
        db.execute("""
            UPDATE mission_outbox SET sent=?,lease=NULL WHERE id=? AND lease=? AND sent=0
            AND (? IS NULL OR clan=?) AND (? IS NULL OR platform=?)
        """, (int(success), job_id, lease, clan, clan, platform, platform))


def deliver(store):
    from .platforms import discord, telegram

    settings = store.get_settings()
    platforms = tuple(p for p in ("discord", "telegram") if settings.get(f"{p}_token"))
    if not platforms:
        return
    for _ in range(6):
        job = claim(store, platforms)
        if not job:
            return
        try:
            if job["platform"] == "discord":
                discord(settings["discord_token"], "POST", f"/channels/{job['destination']}/messages",
                        {"content": job["body"], "allowed_mentions": {"parse": []}})
            else:
                telegram(settings["telegram_token"], "sendMessage",
                         {"chat_id": job["destination"], "text": job["body"]})
        except Exception as error:
            LOG.warning("No se pudo publicar una misión en %s (%s).", job["platform"], type(error).__name__)
            finish(store, job["id"], job["lease"], False)
        else:
            finish(store, job["id"], job["lease"], True)
