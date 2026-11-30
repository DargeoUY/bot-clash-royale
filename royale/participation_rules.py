"""Date-effective scoring for clan participation."""

import json

SCHEMA = """
CREATE TABLE IF NOT EXISTS participation_rule_meta (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    starts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS participation_rules (
    clan TEXT NOT NULL REFERENCES clans(tag) ON DELETE CASCADE,
    since TEXT NOT NULL,
    settings TEXT NOT NULL,
    PRIMARY KEY(clan,since)
);
"""
LABELS = {"donations": "Por donación", "river": "Por batalla del río", "decks": "Por mazo de guerra usado",
          "missions": "Multiplicador de premios de misiones"}
DEFAULTS = {"donations": 1, "cap": 20, "river": 3, "decks": 5, "missions": 1, "legacy_bonus": 0}


def rule_at(db, clan, day):
    row = db.execute("SELECT settings FROM participation_rules WHERE clan=? AND since<=? ORDER BY since DESC LIMIT 1",
                     (clan, day)).fetchone()
    if row:
        return {**DEFAULTS, **json.loads(row["settings"])}
    boundary = db.execute("SELECT starts FROM participation_rule_meta WHERE singleton=1").fetchone()
    return dict(DEFAULTS, legacy_bonus=5 if boundary and day < boundary["starts"] else 0)


def scores(row, config):
    return {
        "donation_points": min(row["donations"], config["cap"]) * config["donations"],
        "river_points": row["river"] * config["river"],
        "deck_points": row["decks"] * config["decks"] + (config["legacy_bonus"] if row["decks"] else 0),
        "award_points": row["mission_points"] * config["missions"],
    }
