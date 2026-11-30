import base64
import hashlib
import os
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo
from contextlib import contextmanager
from pathlib import Path

from cryptography.fernet import Fernet

from . import account_security, card_catalog, clan_trends, participation_rules, rewards, tournaments, wa_group_management, web_profiles
from .missions import SCHEMA as MISSION_SCHEMA

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY, login TEXT NOT NULL UNIQUE, password TEXT NOT NULL, super INTEGER NOT NULL,
 version INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS clans (
 tag TEXT PRIMARY KEY, name TEXT NOT NULL, added INTEGER NOT NULL, updated INTEGER, river_updated INTEGER,
 score INTEGER NOT NULL DEFAULT 0, war_trophies INTEGER NOT NULL DEFAULT 0,
 discord TEXT UNIQUE, telegram TEXT UNIQUE, wa_enabled INTEGER NOT NULL DEFAULT 0,
 wa_group TEXT UNIQUE, wa_generation INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS access (
 user_id INTEGER REFERENCES users(id) ON DELETE CASCADE, clan TEXT REFERENCES clans(tag) ON DELETE CASCADE,
 role TEXT NOT NULL CHECK(role IN ('lider','sublider')), PRIMARY KEY(user_id,clan)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, secret BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS royale_keys (
 digest TEXT PRIMARY KEY, secret BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS followed_clans (
 user_id INTEGER REFERENCES users(id) ON DELETE CASCADE, clan TEXT REFERENCES clans(tag) ON DELETE CASCADE,
 PRIMARY KEY(user_id,clan)
);
CREATE TABLE IF NOT EXISTS members (
 clan TEXT REFERENCES clans(tag) ON DELETE CASCADE, tag TEXT, name TEXT NOT NULL,
 joined INTEGER NOT NULL, checked INTEGER, present INTEGER NOT NULL, role TEXT,
 trophies INTEGER NOT NULL, donations INTEGER NOT NULL, received INTEGER NOT NULL,
 last_seen TEXT, fame INTEGER NOT NULL DEFAULT 0, decks INTEGER NOT NULL DEFAULT 0,
 decks_today INTEGER NOT NULL DEFAULT 0, gap INTEGER,
 PRIMARY KEY(clan,tag)
);
CREATE TABLE IF NOT EXISTS battles (
 clan TEXT REFERENCES clans(tag) ON DELETE CASCADE, tag TEXT, event TEXT, played INTEGER NOT NULL,
 name TEXT NOT NULL, trophies INTEGER NOT NULL, river INTEGER NOT NULL,
 PRIMARY KEY(clan,tag,event)
);
CREATE INDEX IF NOT EXISTS battles_period ON battles(clan,played);
CREATE TABLE IF NOT EXISTS daily (
 clan TEXT REFERENCES clans(tag) ON DELETE CASCADE, day TEXT, tag TEXT, name TEXT,
 trophies INTEGER, donations INTEGER, received INTEGER, fame INTEGER, decks INTEGER,
 PRIMARY KEY(clan,day,tag)
);
CREATE TABLE IF NOT EXISTS river_standings (
 clan TEXT PRIMARY KEY REFERENCES clans(tag) ON DELETE CASCADE, standings TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS participation_daily (
 clan TEXT REFERENCES clans(tag) ON DELETE CASCADE, day TEXT, tag TEXT, name TEXT NOT NULL,
 donations INTEGER NOT NULL DEFAULT 0, decks INTEGER NOT NULL DEFAULT 0,
 war_observed INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(clan,day,tag)
);
CREATE TABLE IF NOT EXISTS participation_war_counters (
 clan TEXT REFERENCES clans(tag) ON DELETE CASCADE, tag TEXT, observed INTEGER NOT NULL,
 period INTEGER, decks INTEGER NOT NULL, PRIMARY KEY(clan,tag)
);
CREATE TABLE IF NOT EXISTS discord_created_channels (
 guild TEXT NOT NULL, channel TEXT NOT NULL, PRIMARY KEY(guild,channel)
);
CREATE TABLE IF NOT EXISTS discord_ranking_channels (
 guild TEXT, metric TEXT, channel TEXT NOT NULL, PRIMARY KEY(guild,metric)
);
CREATE TABLE IF NOT EXISTS links (
 digest TEXT PRIMARY KEY, clan TEXT REFERENCES clans(tag) ON DELETE CASCADE,
 platform TEXT NOT NULL, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS clan_rules (
 clan TEXT PRIMARY KEY REFERENCES clans(tag) ON DELETE CASCADE, rules TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wa_invites (
 clan TEXT PRIMARY KEY REFERENCES clans(tag) ON DELETE CASCADE, group_id TEXT NOT NULL, url TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wa_players (
 clan TEXT REFERENCES clans(tag) ON DELETE CASCADE, player TEXT NOT NULL, phone TEXT, lid TEXT,
 PRIMARY KEY(clan,player), UNIQUE(clan,phone), UNIQUE(clan,lid), CHECK(phone IS NOT NULL OR lid IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS wa_players_tag ON wa_players(player);
CREATE TABLE IF NOT EXISTS wa_join (
 clan TEXT REFERENCES clans(tag) ON DELETE CASCADE, phone TEXT, lid TEXT, expires INTEGER NOT NULL,
 chosen INTEGER NOT NULL DEFAULT 0 CHECK(chosen IN (0,1))
);
CREATE INDEX IF NOT EXISTS wa_join_identity ON wa_join(phone,lid,expires);
CREATE TABLE IF NOT EXISTS wa_state (
 clan TEXT PRIMARY KEY REFERENCES clans(tag) ON DELETE CASCADE, generation INTEGER NOT NULL,
 state TEXT NOT NULL, qr TEXT, groups TEXT NOT NULL, updated INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
 id TEXT PRIMARY KEY, guild TEXT NOT NULL, token TEXT NOT NULL, app TEXT NOT NULL,
 created INTEGER NOT NULL, claimed INTEGER, done INTEGER,
 action TEXT NOT NULL DEFAULT 'crear-servidor', channel TEXT
);
CREATE TABLE IF NOT EXISTS ai_clan_limits (
 clan TEXT PRIMARY KEY REFERENCES clans(tag) ON DELETE CASCADE, enabled INTEGER NOT NULL,
 daily_limit INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_clan_routing (
 clan TEXT PRIMARY KEY REFERENCES clans(tag) ON DELETE CASCADE,
 mode TEXT NOT NULL, chain TEXT NOT NULL, budget INTEGER
);
CREATE TABLE IF NOT EXISTS ai_clan_keys (
 clan TEXT REFERENCES clans(tag) ON DELETE CASCADE, provider TEXT NOT NULL, secret BLOB NOT NULL,
 PRIMARY KEY(clan,provider)
);
CREATE TABLE IF NOT EXISTS ai_key_cooldowns (
 fingerprint TEXT PRIMARY KEY, until INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_user_limits (
 platform TEXT NOT NULL, actor TEXT NOT NULL, daily_limit INTEGER NOT NULL,
 PRIMARY KEY(platform,actor)
);
CREATE TABLE IF NOT EXISTS ai_usage (
 event TEXT PRIMARY KEY, at INTEGER NOT NULL, day TEXT NOT NULL, clan TEXT NOT NULL,
 platform TEXT NOT NULL, actor TEXT NOT NULL, label TEXT NOT NULL, status TEXT NOT NULL, budget_cost INTEGER NOT NULL,
 provider TEXT NOT NULL DEFAULT 'deepseek',
 input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,
 cached_tokens INTEGER NOT NULL DEFAULT 0, estimated_cost INTEGER NOT NULL DEFAULT 0, http_status INTEGER,
 key_source TEXT NOT NULL DEFAULT 'general', fallbacks TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ai_usage_day ON ai_usage(day);
CREATE INDEX IF NOT EXISTS ai_usage_clan_day ON ai_usage(clan,day);
CREATE INDEX IF NOT EXISTS ai_usage_actor_day ON ai_usage(platform,actor,day);
CREATE INDEX IF NOT EXISTS ai_usage_pending ON ai_usage(at) WHERE status='pending';
CREATE TABLE IF NOT EXISTS player_verified (
 platform TEXT NOT NULL, actor TEXT NOT NULL, player TEXT NOT NULL,
 clan TEXT NOT NULL REFERENCES clans(tag) ON DELETE CASCADE, verified INTEGER NOT NULL,
 PRIMARY KEY(platform,clan,actor), UNIQUE(platform,clan,player)
);
CREATE INDEX IF NOT EXISTS player_verified_tag ON player_verified(player);
CREATE TABLE IF NOT EXISTS deck_shares (
    code TEXT PRIMARY KEY, digest TEXT NOT NULL UNIQUE, cards TEXT NOT NULL, expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS deck_shares_expiry ON deck_shares(expires);
CREATE TABLE IF NOT EXISTS observed_battles (
 clan TEXT NOT NULL REFERENCES clans(tag) ON DELETE CASCADE, player TEXT NOT NULL,
 battle TEXT NOT NULL, played INTEGER NOT NULL, kind TEXT NOT NULL, rounds INTEGER NOT NULL, cards TEXT,
 PRIMARY KEY(clan,player,battle)
);
CREATE INDEX IF NOT EXISTS observed_battles_period ON observed_battles(clan,played,player);
CREATE INDEX IF NOT EXISTS observed_battles_player ON observed_battles(clan,player,played DESC);
CREATE TABLE IF NOT EXISTS participation_hourly (
 clan TEXT NOT NULL REFERENCES clans(tag) ON DELETE CASCADE, metric TEXT NOT NULL,
 day TEXT NOT NULL, updated INTEGER NOT NULL, ranking TEXT NOT NULL, PRIMARY KEY(clan,metric)
);
CREATE TABLE IF NOT EXISTS clan_reports (
 clan TEXT PRIMARY KEY REFERENCES clans(tag) ON DELETE CASCADE, settings TEXT NOT NULL,
 discord_guild TEXT, telegram_group TEXT, whatsapp_group TEXT, whatsapp_generation INTEGER
);
CREATE TABLE IF NOT EXISTS clan_suggestions (
 clan TEXT PRIMARY KEY REFERENCES clans(tag) ON DELETE CASCADE, phone BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS suggestion_outbox (
 id INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT UNIQUE,
 clan TEXT REFERENCES clans(tag) ON DELETE CASCADE, generation INTEGER, destination BLOB NOT NULL,
 body BLOB NOT NULL, created INTEGER NOT NULL, available INTEGER NOT NULL, sent INTEGER NOT NULL DEFAULT 0,
 lease TEXT
);
CREATE INDEX IF NOT EXISTS suggestion_delivery ON suggestion_outbox(clan,sent,available);
CREATE TABLE IF NOT EXISTS report_outbox (
 id INTEGER PRIMARY KEY, clan TEXT NOT NULL REFERENCES clans(tag) ON DELETE CASCADE,
 kind TEXT NOT NULL, cycle TEXT NOT NULL, platform TEXT NOT NULL, destination TEXT NOT NULL,
 binding TEXT NOT NULL, generation INTEGER NOT NULL, body TEXT NOT NULL, available INTEGER NOT NULL,
 expires INTEGER NOT NULL, sent INTEGER NOT NULL DEFAULT 0, lease TEXT,
 UNIQUE(clan,kind,cycle,platform,destination)
);
CREATE INDEX IF NOT EXISTS report_delivery ON report_outbox(platform,sent,available);
CREATE TABLE IF NOT EXISTS inactivity_alerts (
 clan TEXT NOT NULL REFERENCES clans(tag) ON DELETE CASCADE, player TEXT NOT NULL,
 episode INTEGER NOT NULL, PRIMARY KEY(clan,player)
);
CREATE TABLE IF NOT EXISTS discord_layout (
 guild TEXT NOT NULL, layout_key TEXT NOT NULL, discord_id TEXT NOT NULL,
 PRIMARY KEY(guild,layout_key)
);
CREATE TABLE IF NOT EXISTS river_decks (
 clan TEXT NOT NULL REFERENCES clans(tag) ON DELETE CASCADE, player TEXT NOT NULL,
 battle TEXT NOT NULL, round INTEGER NOT NULL, played INTEGER NOT NULL, cards TEXT NOT NULL,
 PRIMARY KEY(clan,player,battle,round)
);
CREATE INDEX IF NOT EXISTS river_decks_recent ON river_decks(clan,player,played DESC);
CREATE TABLE IF NOT EXISTS discord_logins (
 discord_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS wa_group_admission (
 clan TEXT PRIMARY KEY REFERENCES clans(tag) ON DELETE CASCADE, group_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS login_limits (scope TEXT PRIMARY KEY, count INTEGER NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
 id INTEGER PRIMARY KEY, at INTEGER NOT NULL, actor TEXT NOT NULL, clan TEXT, action TEXT NOT NULL
);
"""

def unlink_departed_whatsapp(db, clan, player, observed_after):
    link = db.execute("""
        DELETE FROM wa_players WHERE clan=? AND player=? AND NOT EXISTS (
            SELECT 1 FROM player_verified WHERE platform='whatsapp' AND clan=? AND player=? AND verified>=?
        ) RETURNING phone,lid
    """, (clan, player, clan, player, observed_after)).fetchone()
    if not link:
        return False
    db.execute("DELETE FROM player_verified WHERE platform='whatsapp' AND clan=? AND player=?", (clan, player))
    db.execute("DELETE FROM wa_join WHERE clan=? AND (phone=? OR (lid=? AND (phone IS NULL OR ? IS NULL)))",
               (clan, link["phone"], link["lid"], link["phone"]))
    return True


class Store:
    def __init__(self, path, secret):
        self.path = path
        self.identity_key = hashlib.sha256(secret.encode()).digest()
        self.crypto = Fernet(base64.urlsafe_b64encode(self.identity_key))
        Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA + MISSION_SCHEMA + card_catalog.SCHEMA + rewards.SCHEMA + web_profiles.SCHEMA + participation_rules.SCHEMA
                             + wa_group_management.SCHEMA + account_security.SCHEMA + tournaments.SCHEMA + clan_trends.SCHEMA)
        with self.db(write=True) as db:
            join_columns = {column["name"] for column in db.execute("PRAGMA table_info(wa_join)")}
            if "chosen" not in join_columns:
                db.execute("ALTER TABLE wa_join ADD COLUMN chosen INTEGER NOT NULL DEFAULT 0 CHECK(chosen IN (0,1))")
            mission_columns = {column["name"] for column in db.execute("PRAGMA table_info(mission_days)")}
            if "progress_reward" not in mission_columns:
                db.execute("ALTER TABLE mission_days ADD COLUMN progress_reward INTEGER NOT NULL DEFAULT 0")
            card_catalog.seed(db)
            participation_model = db.execute("INSERT OR IGNORE INTO participation_rule_meta VALUES (1,?)",
                                             (datetime.now(ZoneInfo("America/Montevideo")).date().isoformat(),))
            if participation_model.rowcount:
                db.execute("DELETE FROM participation_hourly")
                db.execute("""
                    INSERT OR IGNORE INTO web_profiles(user_id,clan)
                    SELECT u.id,COALESCE(
                      (SELECT a.clan FROM access a WHERE a.user_id=u.id
                       ORDER BY CASE a.role WHEN 'lider' THEN 0 ELSE 1 END,a.clan LIMIT 1),
                      (SELECT f.clan FROM followed_clans f WHERE f.user_id=u.id ORDER BY f.clan LIMIT 1)
                    )
                    FROM users u WHERE u.super=0 AND
                    (EXISTS (SELECT 1 FROM access WHERE user_id=u.id)
                     OR EXISTS (SELECT 1 FROM followed_clans WHERE user_id=u.id))
                """)
            if "actor_role" not in {column["name"] for column in db.execute("PRAGMA table_info(audit)")}:
                db.execute("ALTER TABLE audit ADD COLUMN actor_role TEXT")
            columns = {column["name"] for column in db.execute("PRAGMA table_info(jobs)")}
            if "action" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN action TEXT NOT NULL DEFAULT 'crear-servidor'")
            if "channel" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN channel TEXT")
            if "payload" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN payload TEXT")
            usage_columns = {column["name"] for column in db.execute("PRAGMA table_info(ai_usage)")}
            if "provider" not in usage_columns:
                db.execute("ALTER TABLE ai_usage ADD COLUMN provider TEXT NOT NULL DEFAULT 'deepseek'")
            if "http_status" not in usage_columns:
                db.execute("ALTER TABLE ai_usage ADD COLUMN http_status INTEGER")
            if "key_source" not in usage_columns:
                db.execute("ALTER TABLE ai_usage ADD COLUMN key_source TEXT NOT NULL DEFAULT 'general'")
            if "fallbacks" not in usage_columns:
                db.execute("ALTER TABLE ai_usage ADD COLUMN fallbacks TEXT NOT NULL DEFAULT ''")
            db.execute("CREATE INDEX IF NOT EXISTS ai_usage_provider_day ON ai_usage(provider,day)")
        os.chmod(path, 0o600)

    @contextmanager
    def db(self, write=False, timeout=15):
        db = sqlite3.connect(self.path, timeout=timeout)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def get_settings(self):
        with self.db() as db:
            return {row["key"]: self.crypto.decrypt(row["secret"]).decode()
                    for row in db.execute("SELECT * FROM settings")}

    def set_settings(self, entries):
        with self.db(write=True) as db:
            for key, value in entries.items():
                if value:
                    db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",
                               (key, self.crypto.encrypt(value.encode())))
                else:
                    db.execute("DELETE FROM settings WHERE key=?", (key,))

    def get_royale_keys(self):
        with self.db() as db:
            return [(row["digest"], self.crypto.decrypt(row["secret"]).decode())
                    for row in db.execute("SELECT digest,secret FROM royale_keys ORDER BY rowid")]
