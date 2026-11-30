"""Clan activity, period finishes and delivery on linked platforms."""

import json
import logging
import secrets
import time
from datetime import datetime, timedelta

from .decks import add_podium_decks, deck_lines, whatsapp_deck_lines
from .rankings import METRICS, TZ, get_ranking, midnight, oldest_day, parse_battle_time, period_start

LOG = logging.getLogger(__name__)
PERIOD_METRICS = frozenset(metric for metric in METRICS if metric.endswith(("-semanal", "-mensual")))
DEFAULTS = {"metrics": [], "automatic": False, "discord": "", "telegram": False, "whatsapp": False,
            "inactivity": "", "inactive_days": 7, "inactive_telegram": False, "inactive_whatsapp": False}
GAME_MINUTES_PER_ROUND = 3


def member_activity(db, clan, now, inactive_days):
    today = datetime.fromtimestamp(now, TZ).date()
    week = midnight(period_start("semanal", today))
    month = midnight(today.replace(day=1))
    members = db.execute("""
        WITH activity AS (
            SELECT player,
                SUM(CASE WHEN played>=? THEN rounds ELSE 0 END) AS week,
                SUM(CASE WHEN played>=? THEN rounds ELSE 0 END) AS month
            FROM observed_battles WHERE clan=? AND played BETWEEN ? AND ? GROUP BY player
        )
        SELECT m.*,a.week,a.month, (SELECT MAX(b.played) FROM observed_battles b
                WHERE b.clan=m.clan AND b.player=m.tag AND b.played<=?) AS last_battle
        FROM members m
        LEFT JOIN activity a ON a.player=m.tag
        WHERE m.clan=? AND m.present=1 ORDER BY m.trophies DESC,m.tag
    """, (week, month, clan, min(week, month), now, now, clan))
    result = []
    for member in members:
        try:
            seen = parse_battle_time(member["last_seen"])
            if seen > now:
                seen = 0
        except (TypeError, ValueError):
            seen = 0
        latest = max(seen, member["last_battle"] or 0)
        # A recent arrival is given the same observation window as any other member.
        inactive = bool(latest and now - max(latest, member["joined"]) >= inactive_days * 86400)
        result.append(dict(member, activity_at=latest or None, inactive=inactive,
                           week_minutes=(member["week"] or 0) * GAME_MINUTES_PER_ROUND,
                           month_minutes=(member["month"] or 0) * GAME_MINUTES_PER_ROUND))
    return result


def binding(info, platform):
    if platform == "whatsapp":
        return (info["wa_group"], info["wa_generation"]) if info["wa_enabled"] and info["wa_group"] else (None, 0)
    return info[platform], 0


def preferences(db, info):
    saved = db.execute("SELECT * FROM clan_reports WHERE clan=?", (info["tag"],)).fetchone()
    if not saved:
        layout = db.execute("SELECT layout_key,discord_id FROM discord_layout WHERE guild=? AND layout_key IN ('ganadores','inactivos')",
                            (info["discord"],))
        channels = {row["layout_key"]: row["discord_id"] for row in layout}
        return dict(DEFAULTS, discord=channels.get("ganadores", ""), inactivity=channels.get("inactivos", ""))
    config = {**DEFAULTS, **json.loads(saved["settings"])}
    if saved["discord_guild"] != info["discord"]:
        config.update(discord="", inactivity="")
    if saved["telegram_group"] != info["telegram"]:
        config.update(telegram=False, inactive_telegram=False)
    if (saved["whatsapp_group"], saved["whatsapp_generation"]) != binding(info, "whatsapp"):
        config.update(whatsapp=False, inactive_whatsapp=False)
    return config


def save(db, info, config):
    group, generation = binding(info, "whatsapp")
    db.execute("INSERT OR REPLACE INTO clan_reports VALUES (?,?,?,?,?,?)",
               (info["tag"], json.dumps(config), info["discord"], info["telegram"], group, generation))


def destinations(info, config):
    targets = {platform: binding(info, platform)[0] for platform in ("telegram", "whatsapp") if config[platform]}
    if config["discord"] and info["discord"]:
        targets["discord"] = config["discord"]
    return {platform: destination for platform, destination in targets.items() if destination}


def inactivity_destinations(info, config):
    targets = {platform: binding(info, platform)[0] for platform in ("telegram", "whatsapp")
               if config.get("inactive_" + platform)}
    if config.get("inactivity") and info["discord"]:
        targets["discord"] = config["inactivity"]
    return {platform: destination for platform, destination in targets.items() if destination}


def queue(db, info, kind, cycle, targets, body, stamp):
    for platform, destination in targets.items():
        account, generation = binding(info, platform)
        if account:
            db.execute("""
                INSERT OR IGNORE INTO report_outbox
                  (clan,kind,cycle,platform,destination,binding,generation,body,available,expires)
                VALUES (?,?,?,?,?,?,?,?,?,?)
            """, (info["tag"], kind, cycle, platform, destination, account,
                  generation, body, stamp, stamp + 2 * 86400))


def safe_label(value):
    return " ".join(value.split()).replace("<", "").replace(">", "")[:70]


def publish(db, info, config, metric, day, now, cycle, *, origin=None):
    targets = destinations(info, config)
    if not targets:
        return False
    today = datetime.fromtimestamp(now, TZ).date()
    first = (day - timedelta(days=day.weekday()) if metric in {"rio", "mazos"} else
             period_start(metric, day) if metric in PERIOD_METRICS else day)
    ranking = [player for player in get_ranking(db, info["tag"], metric, day, today) if player["score"] > 0][:3]
    if not ranking:
        return False
    add_podium_decks(db, info["tag"], metric, day, ranking)
    header = (f"🏆 {METRICS[metric][0]} · {safe_label(info['name'])}\n"
              f"{first:%d/%m/%Y} al {day:%d/%m/%Y}")
    whatsapp = targets.pop("whatsapp", None)
    if whatsapp:
        blocks = [header]
        for medal, player in zip(("🥇", "🥈", "🥉"), ranking):
            label = f"{medal} {safe_label(player['name'])} ({player['tag']}) · {player['score']}"
            blocks.append("\n".join([label, *whatsapp_deck_lines(db, player, origin, limit=1)]))
        queue(db, info, metric, f"{cycle}:0", {"whatsapp": whatsapp}, "\n\n".join(blocks), now)
    if not targets:
        return True
    lines = [header]
    part = 0
    medals = ("🥇", "🥈", "🥉")
    for index, player in enumerate(ranking):
        label = f"{medals[index]} {safe_label(player['name'])} ({player['tag']}) · {player['score']}"
        player_lines = [label]
        for deck in deck_lines(player):
            candidate = "\n".join([*player_lines, deck])
            if len("\n\n".join([*lines, candidate])) > 1900:
                if len(player_lines) > 1:
                    lines.append("\n".join(player_lines))
                queue(db, info, metric, f"{cycle}:{part}", targets, "\n\n".join(lines), now)
                part += 1
                lines = [header]
                player_lines = [label]
            player_lines.append(deck)
        lines.append("\n".join(player_lines))
    queue(db, info, metric, f"{cycle}:{part}", targets, "\n\n".join(lines), now)
    return True


def latest_close(today, metric):
    start = period_start(metric, today)
    return start - timedelta(days=1)


def evaluate(store, now=None):
    now = int(time.time()) if now is None else now
    local = datetime.fromtimestamp(now, TZ)
    today = local.date()
    origin = store.get_settings().get("public_url")
    with store.db(write=True) as db:
        db.execute("DELETE FROM deck_shares WHERE expires<=?", (now,))
        db.execute("DELETE FROM report_outbox WHERE expires<? AND kind='inactivity'", (now - 7 * 86400,))
        db.execute("DELETE FROM report_outbox WHERE expires<? AND kind!='inactivity'", (now - 62 * 86400,))
        clans = db.execute("SELECT c.* FROM clans c JOIN clan_reports r ON r.clan=c.tag").fetchall()
        for info in clans:
            config = preferences(db, info)
            if config["automatic"] and local.hour >= 8 and info["updated"] and info["updated"] >= midnight(today):
                for metric in config["metrics"]:
                    if metric not in PERIOD_METRICS:
                        continue
                    closed = latest_close(today, metric)
                    if not 1 <= (today - closed).days <= 2:
                        continue
                    cycle = f"close:{closed}"
                    if db.execute("SELECT 1 FROM report_outbox WHERE clan=? AND kind=? AND cycle=?",
                                  (info["tag"], metric, cycle + ":0")).fetchone():
                        continue
                    publish(db, info, config, metric, closed, now, cycle, origin=origin)
            targets = inactivity_destinations(info, config)
            if not targets or not info["updated"] or info["updated"] < now - 3600:
                continue
            active = member_activity(db, info["tag"], now, config["inactive_days"])
            alerts = dict(db.execute("SELECT player,episode FROM inactivity_alerts WHERE clan=?", (info["tag"],)))
            for member in active:
                player, episode = member["tag"], member["activity_at"]
                if not member["inactive"] or not episode or alerts.get(player) == episode:
                    continue
                date = datetime.fromtimestamp(episode, TZ)
                body = (f"💤 Jugador inactivo · {safe_label(info['name'])}\n"
                        f"{safe_label(member['name'])} ({player}) · última actividad registrada {date:%d/%m/%Y %H:%M}. "
                        f"Umbral configurado: {config['inactive_days']} días.")
                queue(db, info, "inactivity", f"{player}:{episode}", targets, body, now)
                db.execute("INSERT OR REPLACE INTO inactivity_alerts VALUES (?,?,?)", (info["tag"], player, episode))
        db.execute("DELETE FROM inactivity_alerts WHERE NOT EXISTS (SELECT 1 FROM members m "
                   "WHERE m.clan=inactivity_alerts.clan AND m.tag=inactivity_alerts.player AND m.present=1)")


def claim(store, platforms, *, clan=None, generation=None):
    now = int(time.time())
    marks = ",".join("?" for _ in platforms)
    with store.db(write=True) as db:
        jobs = db.execute(f"""
            SELECT * FROM report_outbox WHERE platform IN ({marks})
            AND sent=0 AND available<=? AND expires>? AND (? IS NULL OR clan=?)
            ORDER BY id LIMIT 30
        """, (*platforms, now, now, clan, clan)).fetchall()
        for job in jobs:
            info = db.execute("SELECT * FROM clans WHERE tag=?", (job["clan"],)).fetchone()
            current = binding(info, job["platform"])
            if clan and generation != current[1]:
                continue
            changed_admin = (job["kind"] == "inactivity" and
                             inactivity_destinations(info, preferences(db, info)).get(job["platform"]) != job["destination"])
            if current != (job["binding"], job["generation"]) or changed_admin:
                db.execute("UPDATE report_outbox SET sent=-1 WHERE id=?", (job["id"],))
                continue
            lease = secrets.token_urlsafe(18)
            db.execute("UPDATE report_outbox SET available=?,lease=? WHERE id=?", (now + 180, lease, job["id"]))
            result = dict(job, lease=lease)
            if job["kind"] == "inactivity" and job["platform"] == "whatsapp":
                player = job["cycle"].split(":", 1)[0]
                link = db.execute("SELECT phone,lid FROM wa_players WHERE clan=? AND player=?", (job["clan"], player)).fetchone()
                if link:
                    result["mention"] = link["lid"] or link["phone"]
            return result
    return None


def finish(store, job_id, lease, success, *, clan=None, platform=None):
    with store.db(write=True) as db:
        db.execute("""
            UPDATE report_outbox SET sent=?,lease=NULL
            WHERE id=? AND lease=? AND sent=0 AND (? IS NULL OR clan=?) AND (? IS NULL OR platform=?)
        """, (int(success), job_id, lease, clan, clan, platform, platform))


def deliver(store):
    from .platforms import discord, private_text_channel, telegram

    settings = store.get_settings()
    platforms = tuple(platform for platform in ("discord", "telegram") if settings.get(f"{platform}_token"))
    if not platforms:
        return
    for _ in range(15):
        job = claim(store, platforms)
        if not job:
            return
        success = False
        try:
            if job["platform"] == "discord":
                if job["kind"] == "inactivity":
                    channel = discord(settings["discord_token"], "GET", f"/channels/{job['destination']}")
                    if not private_text_channel(channel, job["binding"]):
                        with store.db(write=True) as db:
                            db.execute("UPDATE report_outbox SET sent=-1 WHERE id=? AND lease=?",
                                       (job["id"], job["lease"]))
                        continue
                discord(settings["discord_token"], "POST", f"/channels/{job['destination']}/messages",
                        {"content": job["body"], "nonce": str(job["id"]), "enforce_nonce": True,
                         "allowed_mentions": {"parse": []}})
            else:
                telegram(settings["telegram_token"], "sendMessage",
                         {"chat_id": job["destination"], "text": job["body"]})
            success = True
        except Exception as error:
            LOG.warning("No se pudo enviar un aviso del clan por %s (%s).", job["platform"], type(error).__name__)
        finish(store, job["id"], job["lease"], success)
