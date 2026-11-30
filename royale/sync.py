import json
import logging
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import requests

from . import clan_trends
from .decks import deck_cards, river_battle_decks
from .rankings import TZ, battle_details, midnight, oldest_day, parse_battle_time, update_participation
from .store import unlink_departed_whatsapp

LOG = logging.getLogger(__name__)

class Deferred(Exception):
    pass

class ClashAPI:
    def __init__(self, tokens, rate, base="https://api.clashroyale.com/v1", timeout=(4, 7)):
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.blocked = 0
        self.next_slot = 0
        self.failures = 0
        self.lock = threading.Lock()
        self.local = threading.local()
        self.rejected_until = {}
        self.configure(tokens, rate)

    def configure(self, tokens, rate):
        if isinstance(tokens, str):
            tokens = (tokens,)
        with self.lock:
            self.tokens = tuple(dict.fromkeys(token for token in tokens if token))
            self.interval = 1 / rate
            self.rejected_until = {token: until for token, until in self.rejected_until.items() if token in self.tokens}

    def _reserve(self, deadline):
        with self.lock:
            now = time.monotonic()
            slot = max(now, self.next_slot, self.blocked)
            if slot >= deadline or not any(self.rejected_until.get(key, 0) <= slot for key in self.tokens):
                raise Deferred()
            self.next_slot = slot + self.interval
        time.sleep(max(0, slot - time.monotonic()))
        with self.lock:
            now = time.monotonic()
            if self.blocked > now or now >= deadline:
                raise Deferred()
            for token in self.tokens:
                if self.rejected_until.get(token, 0) <= now:
                    return token
        raise Deferred()

    def get(self, path, deadline):
        if not hasattr(self.local, "session"):
            self.local.session = requests.Session()
        while True:
            token = self._reserve(deadline)
            r = self.local.session.get(self.base + path, headers={"Authorization": f"Bearer {token}"}, timeout=self.timeout, allow_redirects=False)
            if r.status_code in (429, 503):
                try:
                    value = r.headers["Retry-After"]
                    delay = float(value) if value.isdigit() else parsedate_to_datetime(value).timestamp() - time.time()
                except (KeyError, TypeError, ValueError, OverflowError):
                    delay = 0
                with self.lock:
                    self.failures = min(6, self.failures + 1)
                    self.blocked = max(self.blocked, time.monotonic() + max(delay, 30 * 2 ** (self.failures - 1)))
                LOG.warning("Clash Royale respondió %s. Pausa compartida entre clanes y claves.", r.status_code)
                raise Deferred()
            if r.status_code in (401, 403):
                with self.lock:
                    was_available = self.rejected_until.get(token, 0) <= time.monotonic()
                    self.rejected_until[token] = time.monotonic() + 300
                if was_available:
                    LOG.warning("Clash Royale rechazó una clave (%s). Revisá la clave y su IP autorizada.", r.status_code)
                continue
            r.raise_for_status()
            with self.lock:
                if time.monotonic() >= self.blocked:
                    self.failures = 0
            return r.json()

def observation_day(stamp):
    return datetime.fromtimestamp(stamp, TZ).date()

def recent_observation(previous, today):
    return bool(previous and today - timedelta(days=1) <= observation_day(previous) <= today)

def record_donations(db, clan, day, player, previous, observed):
    total = player.get("donations")
    if not isinstance(total, int) or total < 0:
        return
    added = 0
    if previous and previous["present"] and recent_observation(observed, day):
        count = previous["donations"]
        added = total - count if total >= count else total
    db.execute("""
        INSERT INTO participation_daily(clan,day,tag,name,donations) VALUES (?,?,?,?,?)
        ON CONFLICT(clan,day,tag) DO UPDATE SET
            name=excluded.name, donations=participation_daily.donations+excluded.donations
    """, (clan, day.isoformat(), player["tag"], player["name"], added))

def record_decks(db, clan, day, member, player, previous, period, now):
    added = 0
    if player:
        count_today = player.get("decksUsedToday")
        total = player.get("decksUsed")
        if not isinstance(count_today, int) or not isinstance(total, int) or min(count_today, total) < 0:
            return
        added = count_today
        if previous and recent_observation(previous["observed"], day) and previous["observed"] >= member["joined"]:
            old_period = previous["period"]
            same_race = (period is None or old_period is None or
                         (period >= old_period and period // 7 == old_period // 7))
            if same_race and total >= previous["decks"]:
                added = total - previous["decks"]
        db.execute("""
            INSERT OR REPLACE INTO participation_war_counters VALUES (?,?,?,?,?)
        """, (clan, member["tag"], now, period, total))
    db.execute("""
        INSERT INTO participation_daily(clan,day,tag,name,decks,war_observed) VALUES (?,?,?,?,?,1)
        ON CONFLICT(clan,day,tag) DO UPDATE SET
            name=excluded.name, decks=participation_daily.decks+excluded.decks, war_observed=1
    """, (clan, day.isoformat(), member["tag"], member["name"], added))

def refresh_clan(store, api, clan, deadline):
    path = "/clans/" + quote(clan, safe="")
    observed_after = int(time.time())
    data = api.get(path, deadline)
    now = int(time.time())
    roster = data["memberList"]
    if (not isinstance(roster, list) or data.get("tag", clan) != clan
            or ("members" in data and data["members"] != len(roster))):
        raise ValueError("Plantel incompleto o correspondiente a otro clan")
    roster_tags = [p["tag"] for p in roster]
    if len(set(roster_tags)) != len(roster_tags):
        raise ValueError("El plantel devolvió jugadores duplicados")
    today = observation_day(now)
    with store.db(write=True) as db:
        observed = db.execute("SELECT updated FROM clans WHERE tag=?", (clan,)).fetchone()[0]
        previous = {p["tag"]: p for p in db.execute(
            "SELECT tag,present,donations FROM members WHERE clan=?", (clan,))}
        db.execute("UPDATE clans SET name=?,updated=?,score=?,war_trophies=? WHERE tag=?",
                   (data["name"], now, data.get("clanScore", 0), data.get("clanWarTrophies", 0), clan))
        clan_trends.observe(db, clan, today, data, len(roster))
        for p in roster:
            record_donations(db, clan, today, p, previous.get(p["tag"]), observed)
            db.execute("""
                INSERT INTO members(clan,tag,name,joined,present,role,trophies,donations,received,last_seen)
                VALUES (?,?,?,?,1,?,?,?,?,?)
                ON CONFLICT(clan,tag) DO UPDATE SET name=excluded.name, joined=CASE WHEN present=1 THEN joined ELSE excluded.joined END,
                    checked=CASE WHEN present=1 THEN checked END, present=1, role=excluded.role,
                    trophies=excluded.trophies, donations=excluded.donations,received=excluded.received,last_seen=excluded.last_seen
            """, (clan, p["tag"], p["name"], now, p.get("role"), p["trophies"], p.get("donations", 0),
                  p.get("donationsReceived", 0), p.get("lastSeen")))
        placeholders = ",".join("?" for _ in roster)
        db.execute(f"UPDATE members SET present=0 WHERE clan=? AND tag NOT IN ({placeholders})",
                   (clan, *roster_tags))
        departed = db.execute(f"SELECT player FROM wa_players WHERE clan=? AND player NOT IN ({placeholders})",
                              (clan, *roster_tags)).fetchall()
        for row in departed:
            unlink_departed_whatsapp(db, clan, row["player"], observed_after)
        if roster_tags:
            # Reconcile old registrations when a player appears on a different live roster.
            moved = db.execute(f"""
                SELECT player FROM player_verified WHERE player IN ({placeholders})
                GROUP BY player HAVING MAX(verified)<? AND SUM(clan!=?)>0
                UNION
                SELECT player FROM wa_players WHERE player IN ({placeholders})
                AND clan!=? AND player NOT IN (SELECT player FROM player_verified WHERE verified>=?)
            """, (*roster_tags, observed_after, clan, *roster_tags, clan, observed_after)).fetchall()
            db.executemany("DELETE FROM wa_players WHERE player=? AND clan!=?",
                           ((row["player"], clan) for row in moved))
            db.executemany("DELETE FROM player_verified WHERE player=? AND clan!=?",
                           ((row["player"], clan) for row in moved))
            db.executemany("UPDATE members SET present=0 WHERE tag=? AND clan!=? AND present=1",
                           ((row["player"], clan) for row in moved))
    return path

def refresh_river(store, api, clan, path, deadline):
    data = api.get(path + "/currentriverrace", deadline)
    participants = (data.get("clan") or {}).get("participants")
    if not isinstance(participants, list):
        return
    now = int(time.time())
    today = observation_day(now)
    by_tag = {p["tag"]: p for p in participants}
    with store.db(write=True) as db:
        if data.get("periodType") in (None, "warDay", "colosseum"):
            period = data.get("periodIndex")
            if not isinstance(period, int):
                period = None
            previous = {p["tag"]: p for p in db.execute(
                "SELECT * FROM participation_war_counters WHERE clan=?", (clan,))}
            for member in db.execute("SELECT tag,name,joined FROM members WHERE clan=? AND present=1", (clan,)):
                player = member["tag"]
                record_decks(db, clan, today, member, by_tag.get(player), previous.get(player), period, now)
        db.execute("UPDATE members SET fame=0,decks=0,decks_today=0 WHERE clan=?", (clan,))
        db.executemany("UPDATE members SET fame=?,decks=?,decks_today=? WHERE clan=? AND tag=?",
                       [(p.get("fame", 0), p.get("decksUsed", 0), p.get("decksUsedToday", 0), clan, p["tag"])
                        for p in participants])
        race = data.get("clans")
        if isinstance(race, list):
            standings = [dict(tag=rival.get("tag"), name=str(rival.get("name", ""))[:80], fame=rival.get("fame", 0))
                         for rival in race if isinstance(rival, dict) and rival.get("tag")
                         and isinstance(rival.get("fame", 0), int)]
            db.execute("INSERT OR REPLACE INTO river_standings VALUES (?,?)", (clan, json.dumps(standings)))
        db.execute("UPDATE clans SET river_updated=? WHERE tag=?", (now, clan))

def refresh_battles(store, api, member, deadline):
    clan, tag = member["clan"], member["tag"]
    stamp = int(time.time())
    result = api.get("/players/" + quote(tag, safe="") + "/battlelog", deadline)
    if not isinstance(result, list):
        raise ValueError("Formato de battlelog inesperado")
    events = []
    decks = []
    timestamps = []
    last_check = member["checked"] or member["joined"]
    activity = []
    for battle in result:
        try:
            timestamps.append(parse_battle_time(battle["battleTime"]))
        except (KeyError, TypeError, ValueError):
            continue
        details = battle_details(battle, tag, clan, member["joined"])
        if not details:
            continue
        key, played, gained, river, kind, player = details
        if gained or river:
            events.append((clan, tag, key, played, member["name"], gained, river))
        used = river_battle_decks(player) if river else []
        if river:
            for index, cards in used:
                decks.append((clan, tag, key, index, played, json.dumps(cards, ensure_ascii=False)))
        rounds = player.get("rounds")
        if not isinstance(rounds, list) or not 1 <= len(rounds) <= 3:
            rounds = used
        ordinary = deck_cards(player.get("cards")) if not river else []
        activity.append((clan, tag, key, played, kind, max(1, len(rounds)),
                         json.dumps(ordinary, ensure_ascii=False) if ordinary else None))
    gap = stamp if len(timestamps) >= 25 and min(timestamps) > last_check else None
    with store.db(write=True) as db:
        db.executemany("INSERT OR IGNORE INTO battles VALUES (?,?,?,?,?,?,?)", events)
        db.executemany("INSERT OR IGNORE INTO river_decks VALUES (?,?,?,?,?,?)", decks)
        db.executemany("""
            INSERT INTO observed_battles VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(clan,player,battle) DO UPDATE SET
                rounds=MAX(rounds,excluded.rounds), cards=COALESCE(excluded.cards,cards)
        """, activity)
        db.execute("UPDATE members SET checked=?, gap=COALESCE(?,gap) WHERE clan=? AND tag=? AND joined=?",
                   (stamp, gap, clan, tag, member["joined"]))

def sample(store, api, deadline):
    def safely(task, *args):
        try:
            return task(store, api, *args, deadline)
        except Deferred:
            return None
        except requests.HTTPError as error:
            LOG.warning("Consulta Clash Royale falló (%s): %s", error.response.status_code, task.__name__)
        except (requests.RequestException, ValueError, KeyError, TypeError):
            LOG.warning("Consulta Clash Royale falló: %s", task.__name__)

    with store.db() as db:
        clans = [p["tag"] for p in db.execute("SELECT tag FROM clans ORDER BY COALESCE(updated,0),tag")]
    active = []
    for clan in clans:
        path = safely(refresh_clan, clan)
        if path:
            active.append(clan)
            safely(refresh_river, clan, path)
    today = datetime.now(TZ).date()
    if active:
        with store.db() as db:
            members = list(db.execute(
                f"SELECT * FROM members WHERE present=1 AND clan IN ({','.join('?' for _ in active)}) "
                "ORDER BY COALESCE(checked,0),clan,tag", active))
        pending = set()
        with ThreadPoolExecutor(max_workers=8) as pool:
            for member in members:
                if time.monotonic() >= deadline or api.blocked > time.monotonic():
                    break
                pending.add(pool.submit(safely, refresh_battles, member))
                if len(pending) >= 8:
                    done, pending = wait(pending, return_when=FIRST_COMPLETED)
                    for future in done:
                        future.result()
            for future in pending:
                future.result()
    oldest = oldest_day(today)
    now = int(time.time())
    with store.db(write=True) as db:
        for clan in active:
            updated = db.execute("SELECT updated FROM clans WHERE tag=?", (clan,)).fetchone()[0]
            observed = datetime.fromtimestamp(updated, TZ).date().isoformat()
            db.execute("""
                INSERT OR REPLACE INTO daily
                SELECT clan,?,tag,name,trophies,donations,received,fame,decks
                FROM members WHERE clan=? AND present=1
            """, (observed, clan))
            update_participation(db, clan, now)
        db.execute("DELETE FROM battles WHERE played<?", (midnight(oldest),))
        db.execute("DELETE FROM observed_battles WHERE played<?", (midnight(oldest),))
        db.execute("DELETE FROM river_decks WHERE played<?", (midnight(oldest),))
        db.execute("DELETE FROM daily WHERE day<?", (oldest.isoformat(),))
        db.execute("DELETE FROM clan_trend_daily WHERE day<?", (oldest.isoformat(),))
        db.execute("DELETE FROM participation_daily WHERE day<?", (oldest.isoformat(),))
        db.execute("DELETE FROM participation_war_counters WHERE observed<?", (midnight(oldest),))
        db.execute("DELETE FROM links WHERE expires<?", (now,))
        db.execute("DELETE FROM wa_join WHERE expires<=?", (now,))
        db.execute("DELETE FROM jobs WHERE created<?", (now - 14 * 60,))
        db.execute("DELETE FROM ai_usage WHERE day<?", (oldest.isoformat(),))
        db.execute("DELETE FROM ai_key_cooldowns WHERE until<=?", (now,))
        db.execute("UPDATE ai_usage SET status='unknown' WHERE status='pending' AND at<?", (now - 120,))
        db.execute("DELETE FROM login_limits WHERE expires<?", (now,))
        db.execute("DELETE FROM audit WHERE at<?", (midnight(oldest_day(today, months=3)),))
