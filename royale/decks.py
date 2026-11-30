"""Normalize card data and store the decks shown on the clan dashboard."""

import hashlib
import json
import re
import secrets
import time
from urllib.parse import urlsplit
from datetime import timedelta

from .card_catalog import card_image, card_name, translate_decks
from .rankings import midnight, period_start

TROPHY_RANKINGS = {"copas", "copas-semanal", "copas-mensual"}
RIVER_RANKINGS = {"rio", "rio-semanal", "rio-mensual", "mazos"}


def card_list(raw, *, display_forms=False):
    cards = []
    seen = set()
    if not isinstance(raw, list):
        return cards
    for item in raw:
        if not isinstance(item, dict):
            continue
        card_id = item.get("id")
        name = item.get("name")
        if type(card_id) is not int or card_id in seen or not isinstance(name, str) or not name.strip():
            continue
        seen.add(card_id)
        icons = item.get("iconUrls")
        icons = icons if isinstance(icons, dict) else {}
        level = item.get("evolutionLevel")
        form = {1: "evolutionMedium", 2: "heroMedium"}.get(level) if display_forms and type(level) is int else None
        cards.append({"id": card_id, "name": name.strip()[:60],
                      "image": card_image(icons.get(form)) or card_image(icons.get("medium"))})
    return cards


def deck_cards(raw):
    if not isinstance(raw, list) or len(raw) != 8:
        return []
    cards = card_list(raw, display_forms=True)
    return cards if len(cards) == 8 else []


def river_battle_decks(participant):
    rounds = participant.get("rounds")
    if isinstance(rounds, list) and rounds:
        raw_decks = [item.get("cards") for item in rounds[:3] if isinstance(item, dict)]
    else:
        cards = participant.get("cards")
        raw_decks = [cards[start:start + 8] for start in range(0, len(cards), 8)] if (
            isinstance(cards, list) and len(cards) in (8, 16, 24)) else []
    return [(index, deck) for index, raw in enumerate(raw_decks) if (deck := deck_cards(raw))]


def deck_counts(rows, limit):
    counts = {}
    for row in rows:
        cards = json.loads(row["cards"])
        signature = tuple(sorted(card["id"] for card in cards))
        entry = counts.setdefault(signature, {"cards": cards, "observed": row["played"], "uses": 0})
        entry["uses"] += 1
    return sorted(counts.values(), key=lambda deck: (-deck["uses"], -deck["observed"]))[:limit]


def add_podium_decks(db, clan, metric, day, ranking, *, all_players=False):
    river = metric in RIVER_RANKINGS
    first = day - timedelta(days=day.weekday()) if metric in {"rio", "mazos"} else period_start(metric, day)
    if metric in {"donaciones", "copas"}:
        first = day
    start, stop = midnight(first), midnight(day + timedelta(days=1))
    players = ranking if all_players else ranking[:3]
    for player in players:
        args = (clan, player["tag"], start, stop)
        war = """SELECT cards,played,battle,round FROM river_decks
                 WHERE clan=? AND player=? AND played>=? AND played<?"""
        normal = """SELECT cards,played,battle,0 AS round FROM observed_battles
                    WHERE clan=? AND player=? AND played>=? AND played<? AND cards IS NOT NULL"""
        if river:
            query, parameters = war, args
        elif metric in TROPHY_RANKINGS:
            query, parameters = normal + " AND kind='ladder'", args
        else:
            query, parameters = normal + " UNION ALL " + war, args + args
        rows = db.execute(query + " ORDER BY played DESC,battle DESC,round DESC", parameters)
        player["podium_decks"] = deck_counts(rows, 4 if river else 1)

    translate_decks(db, [deck for player in players for deck in player["podium_decks"]])


def deck_lines(player):
    decks = player.get("podium_decks", [])
    if not decks:
        return ["Sin mazos registrados para este período."]
    return [f"{deck['uses']}× " + ", ".join(card["name"] for card in deck["cards"]) for deck in decks]

def game_deck_url(cards):
    ids = [card["id"] for card in cards]
    if len(ids) != 8 or len(set(ids)) != 8 or any(type(value) is not int or not 10_000_000 <= value <= 99_999_999 for value in ids):
        return None
    return "https://link.clashroyale.com/deck/es?deck=" + ";".join(map(str, ids))


def share_origin(value):
    try:
        parsed = urlsplit(value or "")
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            return None
    except ValueError:
        return None
    return value.rstrip("/")


def whatsapp_deck_lines(db, player, origin, *, limit=None):
    blocks = []
    origin = share_origin(origin)
    for index, deck in enumerate(player.get("podium_decks", [])[:limit], 1):
        cards = deck["cards"]
        native = game_deck_url(cards)
        if not native:
            continue
        url = native
        if origin:
            payload = json.dumps(cards, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            digest = hashlib.sha256(payload.encode()).hexdigest()
            now = int(time.time())
            row = db.execute("SELECT code,expires FROM deck_shares WHERE digest=?", (digest,)).fetchone()
            if not row or row["expires"] <= now:
                db.execute("""INSERT INTO deck_shares VALUES (?,?,?,?)
                    ON CONFLICT(digest) DO UPDATE SET code=excluded.code, expires=excluded.expires
                    WHERE deck_shares.expires<=?""",
                    (secrets.token_hex(6), digest, payload, now + 365 * 86400, now))
                row = db.execute("SELECT code FROM deck_shares WHERE digest=?", (digest,)).fetchone()
            url = f"{origin}/m/{row['code']}"
        names = ", ".join(card_name(card["name"]) for card in cards)
        blocks.append(f"Mazo {index} · {names}\nCopiar mazo · {url}")
    return blocks or ["Sin mazos disponibles para compartir en este período."]


def shared_deck(db, code):
    if not re.fullmatch(r"[a-f0-9]{12}", code):
        return None
    row = db.execute("SELECT cards FROM deck_shares WHERE code=? AND expires>?", (code, int(time.time()))).fetchone()
    if not row:
        return None
    cards = json.loads(row["cards"])
    translate_decks(db, [{"cards": cards}])
    return cards
