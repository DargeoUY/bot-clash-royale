from . import participation_rules

import calendar
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from html import escape
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Montevideo")
METRICS = {
    "copas-semanal": ("Copas ganadas · semana", "trophies"),
    "copas-mensual": ("Copas ganadas · mes", "trophies"),
    "rio-semanal": ("Batallas del río · semana", "river"),
    "rio-mensual": ("Batallas del río · mes", "river"),
    "copas": ("Copas clásicas", "trophies"),
    "rio": ("Guerra actual · fama", "fame"),
    "donaciones": ("Donaciones", "donations"),
    "donaciones-semanal": ("Donaciones · semana", "donations"),
    "donaciones-mensual": ("Donaciones · mes", "donations"),
    "mazos": ("Guerra actual · mazos usados", "decks"),
    "participacion-semanal": ("Participación semanal", None),
    "participacion-mensual": ("Participación mensual", None),
}
PERIODIC = frozenset({"copas-semanal", "copas-mensual", "rio-semanal", "rio-mensual"})
DONATION_PERIODS = frozenset({"donaciones-semanal", "donaciones-mensual"})
PARTICIPATION = "participacion-mensual"
PARTICIPATION_METRICS = {"participacion-semanal", PARTICIPATION}
PARTICIPATION_NOTE = (
    "El total suma los puntos de donaciones, batallas del río, mazos de guerra y misiones. "
    "Se aplican las reglas del clan vigentes cada día. Los puntos históricos de guerra anteriores a esta versión "
    "pueden incluir el bono de esa fecha."
)
OVERVIEW_DAILY = {"donaciones-dia": "donations", "mazos-dia": "decks", "jugadores-dia": "active"}
RIVER_TYPES = {"riverRacePvP", "riverRaceDuel", "riverRaceDuelColosseum", "boatBattle"}
ROLES = {"leader": "Líder", "coLeader": "Sublíder", "elder": "Veterano", "member": "Miembro"}

def tag(value):
    if not isinstance(value, str):
        raise ValueError("Ingresá un tag de Clash Royale válido.")
    value = "#" + value.strip().upper().lstrip("#").replace("O", "0")
    if not re.fullmatch(r"#[0289PYLQGRJCUV]{3,15}", value):
        raise ValueError("Ingresá un tag de Clash Royale válido.")
    return value

def period_start(metric, date):
    if metric.endswith("semanal"):
        return date - timedelta(days=date.weekday())
    return date.replace(day=1)

def oldest_day(today, months=12):
    year, month = divmod(today.year * 12 + today.month - 1 - months, 12)
    return today.replace(year=year, month=month + 1, day=min(today.day, calendar.monthrange(year, month + 1)[1]))

def midnight(day):
    return int(datetime.combine(day, datetime.min.time(), TZ).timestamp())

def parse_battle_time(value):
    return int(datetime.strptime(value, "%Y%m%dT%H%M%S.%fZ").replace(tzinfo=timezone.utc).timestamp())

def battle_details(battle, member, clan, joined):
    try:
        stamp = parse_battle_time(battle["battleTime"])
        player = next(p for p in battle["team"] if p["tag"] == member)
    except (KeyError, StopIteration, ValueError, TypeError, AttributeError):
        return None
    if stamp < joined or (player.get("clan") or {}).get("tag") != clan:
        return None
    kind = battle.get("type")
    delta = player.get("trophyChange")
    ladder = kind == "PvP" and (battle.get("gameMode") or {}).get("name") == "Ladder"
    gained = delta if ladder and isinstance(delta, int) and delta > 0 else 0
    river = int(kind in RIVER_TYPES)
    opponents = ",".join(sorted(p.get("tag", "") for p in battle.get("opponent", [])))
    key = hashlib.sha256(f"{battle['battleTime']}:{kind}:{opponents}".encode()).hexdigest()
    return key, stamp, gained, river, ("river" if river else "ladder" if ladder else "other"), player

def score_battle(battle, member, clan, joined):
    details = battle_details(battle, member, clan, joined)
    return details[:4] if details and (details[2] or details[3]) else None


def participation_days(db, clan, start, end):
    rows = {(p["day"], p["tag"]): dict(p, river=0) for p in db.execute("""
        SELECT day,tag,name,donations,decks,war_observed FROM participation_daily
        WHERE clan=? AND day BETWEEN ? AND ? ORDER BY day,tag
    """, (clan, start.isoformat(), end.isoformat()))}
    for battle in db.execute("""
        SELECT tag,name,played FROM battles
        WHERE clan=? AND played>=? AND played<? AND river>0 ORDER BY played
    """, (clan, midnight(start), midnight(end + timedelta(days=1)))):
        day = datetime.fromtimestamp(battle["played"], TZ).date().isoformat()
        tag = battle["tag"]
        row = rows.setdefault((day, tag), dict(day=day, tag=tag, name=battle["name"],
                                              donations=0, decks=0, war_observed=0, river=0))
        row["river"] += 1
    for completion in db.execute("""
        SELECT day,tag,name,points FROM mission_completions
        WHERE clan=? AND day BETWEEN ? AND ? AND points>0
    """, (clan, start.isoformat(), end.isoformat())):
        day, player = completion["day"], completion["tag"]
        row = rows.setdefault((day, player), dict(day=day, tag=player, name=completion["name"],
                                                  donations=0, decks=0, war_observed=0, river=0))
        row["mission_points"] = completion["points"]
    policies = {day: participation_rules.rule_at(db, clan, day) for day, _ in rows}
    for row in rows.values():
        row.setdefault("mission_points", 0)
        breakdown = participation_rules.scores(row, policies[row["day"]])
        row.update(breakdown, score=sum(breakdown.values()))
    return sorted(rows.values(), key=lambda row: (row["day"], row["tag"]))

def clan_overview(db, clan, metric, end, *, start=None):
    start = start or period_start(metric, end)
    days = {(start + timedelta(days=i)).isoformat(): 0 for i in range((end - start).days + 1)}
    if metric in PARTICIPATION_METRICS or metric in OVERVIEW_DAILY:
        entries = participation_days(db, clan, start, end)
        if metric in OVERVIEW_DAILY:
            field = OVERVIEW_DAILY[metric]
            for entry in entries:
                entry["score"] = (int(any(entry[key] for key in ("donations", "river", "decks", "mission_points")))
                                  if field == "active" else entry[field])
    else:
        field = METRICS[metric][1]
        battles = db.execute(f"""
            SELECT played,tag,name,{field} AS score FROM battles
            WHERE clan=? AND played>=? AND played<? AND {field}>0 ORDER BY played
        """, (clan, midnight(start), midnight(end + timedelta(days=1))))
        entries = (dict(battle, day=datetime.fromtimestamp(battle["played"], TZ).date().isoformat())
                   for battle in battles)
    roster = dict(db.execute("SELECT tag,name FROM members WHERE clan=? AND present=1", (clan,)))
    players = {}
    for entry in entries:
        score = entry["score"]
        if score <= 0:
            continue
        days[entry["day"]] += score
        player = players.setdefault(entry["tag"], {"tag": entry["tag"], "score": 0})
        player["name"] = roster.get(entry["tag"], entry["name"])
        player["score"] += score
    leaders = sorted(players.values(), key=lambda p: (-p["score"], p["name"].casefold(), p["tag"]))[:5]
    return {"days": [{"day": day, "score": score} for day, score in days.items()],
            "players": leaders, "total": sum(days.values())}


def participation_ranking(db, clan, day, today, metric=PARTICIPATION):
    def entry(tag, name):
        return dict(tag=tag, name=name, score=0, donations=0, river=0, decks=0, war_observed=0, days_without_decks=0, mission_points=0,
                    donation_points=0, river_points=0, deck_points=0, award_points=0)

    totals = {}
    for row in participation_days(db, clan, max(period_start(metric, day), oldest_day(today)), day):
        player = totals.setdefault(row["tag"], entry(row["tag"], row["name"]))
        player["name"] = row["name"]
        for field in ("score", "donations", "river", "decks", "war_observed", "mission_points",
                      "donation_points", "river_points", "deck_points", "award_points"):
            player[field] += row[field]
        if row["war_observed"] and not row["decks"] and not row["river"]:
            player["days_without_decks"] += 1
    if day == today:
        for member in db.execute("SELECT tag,name FROM members WHERE clan=? AND present=1", (clan,)):
            totals.setdefault(member["tag"], entry(member["tag"], member["name"]))["name"] = member["name"]
    ranked = sorted(totals.values(), key=lambda p: (-p["score"], p["name"].casefold(), p["tag"]))
    return [dict(player, position=index) for index, player in enumerate(ranked, 1)]

def get_ranking(db, clan, metric, day, now=None):
    if metric not in METRICS:
        raise ValueError("Ranking desconocido.")
    if metric in PARTICIPATION_METRICS:
        today = now or datetime.now(TZ).date()
        cached = db.execute("SELECT ranking FROM participation_hourly WHERE clan=? AND metric=? AND day=?",
                            (clan, metric, day.isoformat())).fetchone() if day == today else None
        return json.loads(cached["ranking"]) if cached else participation_ranking(db, clan, day, today, metric)
    field = METRICS[metric][1]
    if metric in PERIODIC or metric in DONATION_PERIODS:
        start = max(period_start(metric, day), oldest_day(now or day))
        # Active members with zero activity are shown in the current standings.
        today = now or datetime.now(TZ).date()
        members = "UNION SELECT tag FROM members WHERE clan=? AND present=1" if day == today else ""
        if metric in DONATION_PERIODS:
            source = "participation_daily WHERE clan=? AND day>=? AND day<=?"
            args = [clan, start.isoformat(), day.isoformat()]
        else:
            source = "battles WHERE clan=? AND played>=? AND played<?"
            args = [clan, midnight(start), midnight(day + timedelta(days=1))]
        if members:
            args.append(clan)
        args.extend([clan, clan])
        rows = db.execute(f"""
            WITH scores AS (
                SELECT tag, MAX(name) AS name, SUM({field}) AS score FROM {source} GROUP BY tag
            ), players AS (SELECT tag FROM scores {members})
            SELECT p.tag, COALESCE(m.name,s.name) AS name, COALESCE(s.score,0) AS score
            FROM players p LEFT JOIN scores s ON s.tag=p.tag
            LEFT JOIN members m ON m.tag=p.tag AND m.clan=?
            WHERE EXISTS (SELECT 1 FROM clans WHERE tag=?)
            ORDER BY score DESC, name COLLATE NOCASE, p.tag
        """, args)
    elif day == (now or datetime.now(TZ).date()):
        rows = db.execute(f"""SELECT tag,name,{field} AS score FROM members
                              WHERE clan=? AND present=1 ORDER BY score DESC,name COLLATE NOCASE,tag""", (clan,))
    else:
        rows = db.execute(f"""SELECT tag,name,{field} AS score FROM daily
                              WHERE clan=? AND day=? ORDER BY score DESC,name COLLATE NOCASE,tag""", (clan, day.isoformat()))
    return [dict(row, position=index) for index, row in enumerate(rows, 1)]

def update_participation(db, clan, stamp):
    day = datetime.fromtimestamp(stamp, TZ).date()
    for metric in sorted(PARTICIPATION_METRICS):
        snapshot = db.execute("SELECT updated FROM participation_hourly WHERE clan=? AND metric=?",
                              (clan, metric)).fetchone()
        if snapshot and snapshot["updated"] // 3600 == stamp // 3600:
            continue
        ranking = participation_ranking(db, clan, day, day, metric)
        db.execute("INSERT OR REPLACE INTO participation_hourly VALUES (?,?,?,?,?)",
                   (clan, metric, day.isoformat(), stamp, json.dumps(ranking, ensure_ascii=False)))


def command_reply(store, clan, message, platform="plain"):
    words = message.strip().lower().split()
    if not words or not words[0].startswith(("/", "!")):
        return None
    command = words[0][1:].split("@")[0]
    aliases = {"trofeos": "copas", "guerra": "rio", "batallas": "rio", "participación": "participacion"}
    prefix = "!" if platform == "whatsapp" else "/"
    emphasis = {"discord": "**", "whatsapp": "*"}.get(platform, "")

    def clean(value, limit=100):
        value = " ".join(value.split())[:limit]
        if emphasis:
            value = re.sub(r"[*_~`|<>#\\]", "", value)
        return escape(value, quote=False) if platform == "telegram" else value

    def bold(value):
        if platform == "telegram":
            return f"<b>{value}</b>"
        return f"{emphasis}{value}{emphasis}"

    def heading(icon, title):
        return f"{icon} {bold(title)}"

    def formatted_score(value):
        return bold(f"{value:,}".replace(",", "."))

    if command == "torneo" and platform in {"whatsapp", "telegram"}:
        from .tournaments import command as tournament_command
        return tournament_command(store, clan, words[1:], platform)

    if command == "ayuda":
        commands = [
            ("📋", "clan", "Resumen y cantidad de miembros del clan"),
            ("🏆", "ranking copas semanal", "Copas ganadas esta semana"),
            ("🏆", "ranking copas mensual", "Copas ganadas este mes"),
            ("👑", "ranking copas", "Copas actuales de cada jugador"),
            ("⚔️", "ranking rio semanal", "Batallas del río de esta semana"),
            ("⚔️", "ranking rio mensual", "Batallas del río de este mes"),
            ("🔥", "ranking rio", "Fama acumulada en la guerra actual"),
            ("🃏", "ranking mazos", "Mazos usados en la guerra actual"),
            ("🎁", "ranking donaciones", "Donaciones de los miembros"),
            ("📊", "ranking participacion semanal", "Actividad de esta semana"),
            ("📊", "ranking participacion mensual", "Actividad del mes por donaciones, batallas del río, mazos y misiones"),
        ]
        if platform == "discord":
            commands = [(icon, command if not command.startswith("ranking ") else
                         "ranking tipo: " + METRICS[command.removeprefix("ranking ").replace(" ", "-")][0], description)
                        for icon, command, description in commands]
        if platform == "whatsapp":
            commands.append(("📜", "normas", "Ver las normativas del clan"))
        if platform == "telegram":
            commands.append(("🃏", "registrar #TUTAG", "Registrar tu jugador por privado"))
        if platform != "whatsapp":
            commands.append(("💡", "sugerencias_bot", "Enviar una sugerencia para el clan o el bot por privado"))
        if platform in {"whatsapp", "telegram"}:
            commands.append(("🏆", "torneo", "Tabla del torneo seguido por el clan"))
        commands.append(("💬", "ayuda", "Volver a ver esta guía"))
        return heading("🎮", "Comandos del clan") + "\n\n" + "\n".join(
            f"{icon} {bold(prefix + command)} — {description}" for icon, command, description in commands
        )
    with store.db() as db:
        info = db.execute("SELECT * FROM clans WHERE tag=?", (clan,)).fetchone()
        if not info:
            return "Este grupo todavía no está vinculado a un clan."
        if command == "clan":
            count = db.execute("SELECT count(*) FROM members WHERE clan=? AND present=1", (clan,)).fetchone()[0]
            return (f"{heading('🛡️', clean(info['name']))}\n{clan}\n\n"
                    f"👥 Miembros · {count}/50\n🏆 Copas de clan · {formatted_score(info['score'])}\n"
                    f"⚔️ Trofeos de guerra · {formatted_score(info['war_trophies'])}")
        if command not in ("ranking", "guerra", "participacion", "participación"):
            return None
        if command == "ranking":
            parts = words[1:]
        elif command == "guerra":
            parts = ["rio", *words[1:]]
        else:
            parts = ["participacion", *(words[1:] or ["mensual"])]
        key = aliases.get(parts[0], parts[0]) if parts else "copas-semanal"
        metric = "-".join([key, *parts[1:]])
        if metric == "participacion":
            metric = PARTICIPATION
        if metric not in METRICS:
            return f"Ranking desconocido. Escribí {prefix}ayuda para ver las opciones."
        rows = get_ranking(db, clan, metric, datetime.now(TZ).date())
        version = info["river_updated"] if metric in {"rio", "mazos"} else info["updated"]
        if metric in PERIODIC:
            version = db.execute("SELECT MIN(COALESCE(checked,0)) FROM members WHERE clan=? AND present=1", (clan,)).fetchone()[0]
        if metric in PARTICIPATION_METRICS:
            snapshot = db.execute("SELECT updated FROM participation_hourly WHERE clan=? AND metric=?", (clan, metric)).fetchone()
            if snapshot:
                version = snapshot["updated"]
        stamp = datetime.fromtimestamp(version, TZ).strftime("%d/%m %H:%M") if version else "pendiente"
        icon = "📊" if metric in PARTICIPATION_METRICS else "🎁" if metric == "donaciones" else "🏆" if metric.startswith("copas") else "⚔️"
        lines = [heading(icon, METRICS[metric][0]), clean(info["name"]), f"🕒 Datos registrados: {stamp}"]
        if metric in PARTICIPATION_METRICS:
            lines.append(PARTICIPATION_NOTE)
            lines.append("D: donaciones · B: batallas · M: mazos · 0M: días de guerra observados sin mazos · 🎯: puntos de misiones.")
        if metric in PERIODIC or metric in PARTICIPATION_METRICS:
            limit = midnight(period_start(metric, datetime.now(TZ).date()))
            gap = db.execute("SELECT 1 FROM members WHERE clan=? AND gap>=? LIMIT 1", (clan, limit)).fetchone()
            if gap:
                lines.append("El registro de partidas tiene cobertura incompleta.")
        lines.append("")
        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        standings = []
        for p in rows[:3 if platform == "whatsapp" else 15]:
            place = medals.get(p["position"], f"{p['position']:02d}.")
            line = f"{place} {clean(p['name'], 45)}  ·  {formatted_score(p['score'])}"
            if metric in PARTICIPATION_METRICS:
                inactive = p["days_without_decks"] if p["war_observed"] else "—"
                line += f" pts · D {p['donations']} · B {p['river']} · M {p['decks']} · 0M {inactive} · 🎯 {p['mission_points']}"
            standings.append(line)
        if not rows:
            return "\n".join(lines) + "Todavía no hay datos."
        from .decks import add_podium_decks, deck_lines, whatsapp_deck_lines

        today = datetime.now(TZ).date()
        add_podium_decks(db, clan, metric, today, rows)
        podium = []
        origin = store.get_settings().get("public_url") if platform == "whatsapp" else None
        for player in rows[:3]:
            label = f"{medals[player['position']]} {clean(player['name'], 35)}"
            details = (whatsapp_deck_lines(db, player, origin, limit=1) if platform == "whatsapp"
                       else [clean(deck, 550) for deck in deck_lines(player)])
            podium.append((label, details))
        limit = {"discord": 3950, "telegram": 3900, "whatsapp": 5500}.get(platform, 5500)
        while True:
            descriptions = ([label + "\n" + "\n".join(decks) for label, decks in podium] if platform == "whatsapp"
                            else [label + " · " + "  •  ".join(decks) for label, decks in podium])
            response = "\n".join([*lines, *standings, *descriptions])
            if len(response) <= limit:
                return response
            if len(standings) > 3:
                standings.pop()
                continue
            _, decks = max(podium, key=lambda item: len(item[1]))
            if len(decks) > 1:
                decks.pop()
                continue
            return "\n".join([*lines, *standings, *descriptions])[:limit]
