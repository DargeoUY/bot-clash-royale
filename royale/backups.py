import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta

from .rankings import TZ, midnight, oldest_day


NOTICE_DAYS = 30
PHONE_IN_NAME = re.compile(r"(?<!\d)(?:\+\s*)?(?:\d[\s().-]*){5,}\d")

# These are the only source columns copied into a clan download.
HISTORY_TABLES = (
    ("daily", "clan,day,tag,name,trophies,donations,received,fame,decks", "day"),
    ("participation_daily", "clan,day,tag,name,donations,decks,war_observed", "day"),
    ("battles", "clan,event,tag,name,played,trophies,river", "played"),
    ("mission_completions", "clan,day,tag,name,points", "day"),
    ("observed_battles", "clan,player,battle,played,kind,rounds,cards", "played"),
    ("river_decks", "clan,player,battle,round,played,cards", "played"),
)
HISTORY_SCHEMA = """
CREATE TABLE archive_info (
    clan TEXT PRIMARY KEY, name TEXT NOT NULL, from_day TEXT NOT NULL, through_day TEXT NOT NULL,
    timezone TEXT NOT NULL
);
CREATE TABLE daily (
    clan TEXT, day TEXT, tag TEXT, name TEXT, trophies INTEGER, donations INTEGER,
    received INTEGER, fame INTEGER, decks INTEGER, PRIMARY KEY (clan, day, tag)
);
CREATE TABLE participation_daily (
    clan TEXT, day TEXT, tag TEXT, name TEXT, donations INTEGER, decks INTEGER,
    war_observed INTEGER, PRIMARY KEY (clan, day, tag)
);
CREATE TABLE battles (
    clan TEXT, event TEXT, tag TEXT, name TEXT, played INTEGER, trophies INTEGER,
    river INTEGER, PRIMARY KEY (clan, tag, event)
);
CREATE TABLE mission_completions (
    clan TEXT, day TEXT, tag TEXT, name TEXT, points INTEGER, PRIMARY KEY (clan, day, tag)
);
CREATE TABLE observed_battles (
    clan TEXT, player TEXT, battle TEXT, played INTEGER, kind TEXT, rounds INTEGER, cards TEXT,
    PRIMARY KEY (clan, player, battle)
);
CREATE TABLE river_decks (
    clan TEXT, player TEXT, battle TEXT, round INTEGER, played INTEGER, cards TEXT,
    PRIMARY KEY (clan, player, battle, round)
);
CREATE INDEX battles_period ON battles (clan, played);
"""


def expiring_history(db, clan, today):
    next_cutoff = oldest_day(today + timedelta(days=NOTICE_DAYS))
    battles = [db.execute(f"SELECT MIN(played) FROM {table} WHERE clan=?", (clan,)).fetchone()[0]
               for table in ("battles", "observed_battles", "river_decks")]
    days = [db.execute(f"SELECT MIN(day) FROM {table} WHERE clan=?", (clan,)).fetchone()[0]
            for table in ("daily", "participation_daily", "mission_completions")]
    days.extend(datetime.fromtimestamp(played, TZ).date().isoformat() for played in battles if played is not None)
    cutoff = next_cutoff.isoformat()
    return any(day and day < cutoff for day in days)


def safe_name(name):
    return PHONE_IN_NAME.sub("[número oculto]", name) if name else name


def history_rows(rows):
    for row in rows:
        clan, date_or_event, player, name, *values = row
        yield clan, date_or_event, player, safe_name(name), *values


def save_clan_history(store, path, clan, today):
    oldest = oldest_day(today)
    with store.db() as source, closing(sqlite3.connect(path)) as archive:
        source.execute("BEGIN")
        archive.executescript(HISTORY_SCHEMA)
        archive.execute("INSERT INTO archive_info VALUES (?,?,?,?,?)",
                        (clan["tag"], safe_name(clan["name"]), oldest.isoformat(), today.isoformat(), TZ.key))
        for table, columns, time_column in HISTORY_TABLES:
            if time_column == "played":
                start, end = midnight(oldest), midnight(today + timedelta(days=1))
            else:
                start, end = oldest.isoformat(), (today + timedelta(days=1)).isoformat()
            rows = source.execute(f"SELECT {columns} FROM {table} WHERE clan=? AND {time_column}>=? AND {time_column}<?",
                                  (clan["tag"], start, end))
            placeholders = ",".join("?" for _ in columns.split(","))
            sanitized = history_rows(rows) if ",name," in columns else rows
            archive.executemany(f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", sanitized)
        archive.commit()


def save_full_database(store, path):
    with store.db() as source, closing(sqlite3.connect(path)) as target:
        source.execute("BEGIN")
        source.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        source.backup(target, pages=1024)
