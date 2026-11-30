"""Configure award messages and queue one announcement per rule and period."""

import json
import re
from datetime import datetime

from . import reports
from .rankings import METRICS, TZ, get_ranking, midnight, period_start

SCHEMA = """
CREATE TABLE IF NOT EXISTS reward_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    clan TEXT NOT NULL REFERENCES clans(tag) ON DELETE CASCADE,
    settings TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reward_rules_clan ON reward_rules(clan);
CREATE TABLE IF NOT EXISTS reward_runs (
    rule INTEGER NOT NULL REFERENCES reward_rules(id) ON DELETE CASCADE,
    cutoff TEXT NOT NULL,
    created INTEGER NOT NULL,
    winners INTEGER NOT NULL,
    PRIMARY KEY (rule, cutoff)
);
CREATE TABLE IF NOT EXISTS reward_results (
    rule INTEGER NOT NULL,
    cutoff TEXT NOT NULL,
    snapshot TEXT NOT NULL,
    PRIMARY KEY (rule, cutoff),
    FOREIGN KEY (rule, cutoff) REFERENCES reward_runs(rule, cutoff) ON DELETE CASCADE
);
"""

RANKINGS = {key: METRICS[key][0] for key in METRICS if key in reports.PERIOD_METRICS}
DEFAULTS = {
    "title": "Ganadores del clan", "metric": "participacion-semanal", "places": 3,
    "minimum": 1, "automatic": False, "hour": 8, "no_winner": False,
    "intro": "🏆 {premio} · {clan}\n{ranking} · {desde} al {hasta}",
    "line": "{puesto}. {jugador} · {puntaje}{distincion}",
    "empty": "Nadie alcanzó el mínimo de {minimo} puntos.",
    "ending": "¡Gracias por participar!", "prizes": "",
    "discord": "", "telegram": False, "whatsapp": False,
}
FIELDS = frozenset(("premio", "clan", "ranking", "desde", "hasta", "minimo", "puesto",
                    "jugador", "tag", "puntaje", "distincion"))
TOKEN = re.compile(r"\{([^{}]+)\}")


def validated(fields):
    config = {}
    for name, limit in (("title", 64), ("intro", 210), ("line", 115), ("ending", 210),
                        ("empty", 210), ("prizes", 260), ("discord", 22)):
        value = fields.get(name, "").strip()
        if len(value) > limit:
            raise ValueError(f"El campo {dict(title='nombre', intro='encabezado', line='línea por ganador', ending='cierre', empty='mensaje sin ganadores', prizes='premios', discord='canal de Discord')[name]} admite hasta {limit} caracteres.")
        config[name] = value
    if not config["title"] or not config["line"]:
        raise ValueError("Ingresá un nombre y una línea por ganador.")
    for name in ("intro", "line", "ending", "empty"):
        value = config[name]
        if set(TOKEN.findall(value)) - FIELDS or any(char in TOKEN.sub("", value) for char in "{}"):
            raise ValueError("Revisá las variables entre llaves del mensaje.")
    if "{jugador}" not in config["line"] and "{tag}" not in config["line"]:
        raise ValueError("Incluí {jugador} o {tag} en la línea por ganador.")
    if config["discord"] and not re.fullmatch(r"[0-9]{16,22}", config["discord"]):
        raise ValueError("Ingresá un ID de canal de Discord válido.")
    config["metric"] = fields.get("metric")
    if config["metric"] not in RANKINGS:
        raise ValueError("Elegí un ranking semanal o mensual.")
    for name, start, stop in (("places", 1, 10), ("minimum", 0, 10000000), ("hour", 0, 23)):
        try:
            value = int(fields.get(name, ""))
        except (TypeError, ValueError):
            raise ValueError("Completá los lugares, el puntaje mínimo y la hora.") from None
        if not start <= value <= stop:
            raise ValueError("Elegí de 1 a 10 lugares, un mínimo de 0 a 10.000.000 y una hora de 0 a 23.")
        config[name] = value
    for name in ("automatic", "no_winner", "telegram", "whatsapp"):
        config[name] = fields.get(name) == "1"
    return config


def configurations(db, clan):
    return [dict(json.loads(row["settings"]), id=row["id"]) for row in db.execute(
        "SELECT id,settings FROM reward_rules WHERE clan=? ORDER BY id DESC", (clan,))]


def linked_config(config, info):
    return dict(config, discord=config["discord"] if config.get("discord_binding") == info["discord"] else "",
                telegram=config["telegram"] and config.get("telegram_binding") == info["telegram"],
                whatsapp=config["whatsapp"] and config.get("whatsapp_binding") == list(reports.binding(info, "whatsapp")))


def render_result(db, info, config, cutoff, today):
    metric = config["metric"]
    ranking = get_ranking(db, info["tag"], metric, cutoff, today)
    winners = [entry for entry in ranking if entry["score"] >= config["minimum"]][:config["places"]]
    prizes = config["prizes"].splitlines()
    common = dict.fromkeys(FIELDS, "")
    common.update(premio=config["title"], clan=reports.safe_label(info["name"]), ranking=RANKINGS[metric],
                  desde=period_start(metric, cutoff).strftime("%d/%m/%Y"), hasta=cutoff.strftime("%d/%m/%Y"),
                  minimo=config["minimum"])

    def render(template, extra=None):
        values = common if extra is None else {**common, **extra}
        return TOKEN.sub(lambda match: str(values[match[1]]), template)

    lines = [render(config["intro"])]
    podium = []
    for position, winner in enumerate(winners, 1):
        prize = prizes[position - 1].strip() if position <= len(prizes) else ""
        name = reports.safe_label(winner["name"])
        podium.append({"name": name, "score": winner["score"], "prize": prize})
        lines.append(render(config["line"], dict(
            puesto=position, jugador=name, tag=winner["tag"],
            puntaje=winner["score"], distincion=f" · {prize}" if prize else "")))
    if not winners:
        lines.append(render(config["empty"]) or DEFAULTS["empty"].replace("{minimo}", str(config["minimum"])))
    lines.append(render(config["ending"]))
    return "\n".join(part for part in lines if part.strip()), podium


def preview(db, info, config, cutoff, today):
    message, podium = render_result(db, info, config, cutoff, today)
    return message, len(podium)


def recent_publications(db, clan):
    rows = db.execute("""
        SELECT run.cutoff, run.winners, result.snapshot
        FROM reward_runs run JOIN reward_rules rule ON rule.id=run.rule
        LEFT JOIN reward_results result ON result.rule=run.rule AND result.cutoff=run.cutoff
        WHERE rule.clan=? AND EXISTS (
            SELECT 1 FROM report_outbox sent WHERE sent.clan=rule.clan AND sent.kind='reward'
            AND sent.cycle=(run.rule || ':' || run.cutoff) AND sent.sent=1
        )
        ORDER BY run.created DESC, run.rule DESC LIMIT 6
    """, (clan,))
    return [dict(json.loads(row["snapshot"]) if row["snapshot"] else {"title": "Premio del clan"},
                 cutoff=row["cutoff"], count=row["winners"]) for row in rows]


def enqueue(db, info, config, cutoff, today, now, *, automatic=False):
    if db.execute("SELECT 1 FROM reward_runs WHERE rule=? AND cutoff=?", (config["id"], cutoff.isoformat())).fetchone():
        return "duplicate"
    bound = linked_config(config, info)
    targets = reports.destinations(info, bound)
    if not targets:
        return "no-destination"
    needed = "river_updated" if config["metric"].startswith("rio") else "updated"
    if automatic and (not info[needed] or info[needed] < midnight(cutoff)):
        return "waiting"
    body, podium = render_result(db, info, config, cutoff, today)
    count = len(podium)
    if not count and not config["no_winner"]:
        return "empty"
    if len(body) > 1850:
        return "too-long"
    db.execute("INSERT INTO reward_runs(rule,cutoff,created,winners) VALUES (?,?,?,?)",
               (config["id"], cutoff.isoformat(), now, count))
    db.execute("INSERT INTO reward_results VALUES (?,?,?)",
               (config["id"], cutoff.isoformat(), json.dumps({
                   "title": config["title"], "ranking": RANKINGS[config["metric"]], "podium": podium
               }, ensure_ascii=False)))
    reports.queue(db, info, "reward", f"{config['id']}:{cutoff.isoformat()}", targets, body, now)
    return "queued"


def evaluate(store, now):
    local = datetime.fromtimestamp(now, TZ)
    today = local.date()
    with store.db(write=True) as db:
        for info in db.execute("SELECT c.* FROM clans c WHERE EXISTS (SELECT 1 FROM reward_rules r WHERE r.clan=c.tag)").fetchall():
            for config in configurations(db, info["tag"]):
                cutoff = reports.latest_close(today, config["metric"])
                if config["automatic"] and local.hour >= config["hour"] and 1 <= (today - cutoff).days <= 2:
                    enqueue(db, info, config, cutoff, today, now, automatic=True)
