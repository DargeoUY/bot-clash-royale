"""Daily clan totals and the latest local/global leaderboard observations."""
import logging
import time

import requests

SCHEMA = """
CREATE TABLE IF NOT EXISTS clan_trend_daily (
 clan TEXT NOT NULL REFERENCES clans(tag) ON DELETE CASCADE, day TEXT NOT NULL,
 members INTEGER NOT NULL, score INTEGER, PRIMARY KEY(clan,day)
);
CREATE TABLE IF NOT EXISTS clan_ranking_location (
 clan TEXT PRIMARY KEY REFERENCES clans(tag) ON DELETE CASCADE,
 location INTEGER, name TEXT
);
CREATE TABLE IF NOT EXISTS clan_positions (
 clan TEXT NOT NULL REFERENCES clans(tag) ON DELETE CASCADE,
 scope TEXT NOT NULL, location TEXT NOT NULL, rank INTEGER, observed INTEGER NOT NULL,
 PRIMARY KEY(clan,scope)
);
"""
LOG = logging.getLogger(__name__)


def observe(db, clan, day, payload, count):
    score = payload.get("clanScore")
    db.execute("INSERT OR REPLACE INTO clan_trend_daily VALUES (?,?,?,?)",
               (clan, day.isoformat(), count, score if type(score) is int else None))
    location = payload.get("location") or {}
    identity, name = location.get("id"), location.get("name")
    db.execute("INSERT OR REPLACE INTO clan_ranking_location VALUES (?,?,?)",
               (clan, identity if type(identity) is int else None, name if isinstance(name, str) else None))


def refresh_rankings(store, api, due, deadline):
    from .sync import Deferred

    with store.db() as db:
        clans = db.execute("SELECT clan,location FROM clan_ranking_location").fetchall()
    groups = {"global": [row["clan"] for row in clans]}
    for row in clans:
        if row["location"] is not None:
            groups.setdefault(str(row["location"]), []).append(row["clan"])
    for location in sorted(groups, key=lambda key: due.get(key, 0)):
        now = time.monotonic()
        if now >= deadline:
            break
        if not groups[location] or now < due.get(location, 0):
            continue
        try:
            payload = api.get(f"/locations/{location}/rankings/clans", deadline)
            entries = payload["items"]
            if not isinstance(entries, list):
                raise ValueError
            ranks = {entry["tag"]: entry["rank"] for entry in entries}
        except Deferred:
            break
        except (requests.RequestException, KeyError, ValueError, TypeError):
            LOG.warning("No se pudo consultar la posición de clanes para %s.", location)
            due[location] = now + 900
            continue
        scope = "global" if location == "global" else "local"
        stamp = int(time.time())
        with store.db(write=True) as db:
            db.executemany("INSERT OR REPLACE INTO clan_positions VALUES (?,?,?,?,?)",
                           [(clan, scope, location, ranks.get(clan), stamp) for clan in groups[location]])
        due[location] = now + 1800


def overview(db, clan):
    records = db.execute("""
        SELECT day, members, score FROM (
          SELECT day, members, score FROM clan_trend_daily WHERE clan=?
          UNION ALL
          SELECT day, COUNT(*), NULL FROM daily d WHERE clan=?
            AND NOT EXISTS (SELECT 1 FROM clan_trend_daily t WHERE t.clan=d.clan AND t.day=d.day)
          GROUP BY day
        ) ORDER BY day DESC LIMIT 30
    """, (clan, clan)).fetchall()[::-1]
    location = db.execute("SELECT * FROM clan_ranking_location WHERE clan=?", (clan,)).fetchone()
    positions = {row["scope"]: row for row in db.execute("SELECT * FROM clan_positions WHERE clan=?", (clan,))}
    if not location or not positions.get("local") or positions["local"]["location"] != str(location["location"]):
        positions.pop("local", None)
    return {
        "members": [(row["day"], row["members"]) for row in records],
        "score": [(row["day"], row["score"]) for row in records if row["score"] is not None],
        "positions": positions,
        "local": location["name"] if location else None,
    }
