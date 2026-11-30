"""Spanish card names and official artwork for the deck views."""

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

import requests

IMAGE_ORIGIN = "https://api-assets.clashroyale.com"
TRANSLATION_SOURCE = "https://royaleapi.github.io/cr-api-data/json/cards_i18n.json"
NAME_LIMIT = 60
SCHEMA = """
CREATE TABLE IF NOT EXISTS card_catalog (
    id INTEGER PRIMARY KEY, name_en TEXT NOT NULL, name_es TEXT, image TEXT, custom_name TEXT
);
"""

IMAGE_URL = re.compile(r"https://api-assets\.clashroyale\.com/(?:cards|cardevolutions|cardheroes)/[0-9]+/[A-Za-z0-9_-]+\.png")


def card_image(value):
    return value if isinstance(value, str) and len(value) <= 300 and IMAGE_URL.fullmatch(value) else None


def card_name(value):
    return " ".join(value.split())[:NAME_LIMIT] if isinstance(value, str) else ""


def search_key(value):
    folded = unicodedata.normalize("NFKD", value.casefold())
    return "".join(char for char in folded if not unicodedata.combining(char))


@lru_cache(maxsize=1)
def seed_rows():
    entries = json.loads(Path(__file__).with_name("cards_es.json").read_text(encoding="utf-8"))
    return [(int(card_id), *values) for card_id, values in entries.items()]


def seed(db):
    db.executemany("""
        INSERT INTO card_catalog(id,name_en,name_es,image) VALUES (?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET name_es=excluded.name_es
        WHERE card_catalog.name_es IS NULL AND excluded.name_es IS NOT NULL
    """, seed_rows())


def refresh_official(store, api, deadline):
    source = api.get("/cards", deadline)
    cards = source.get("items") if isinstance(source, dict) else None
    if not isinstance(cards, list) or not cards:
        raise ValueError("El catálogo de Supercell está vacío.")
    support = source.get("supportItems")
    rows = []
    for item in cards + (support if isinstance(support, list) else []):
        if not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0:
            continue
        name = card_name(item.get("name"))
        if not name:
            continue
        icons = item.get("iconUrls")
        image = card_image(icons.get("medium")) if isinstance(icons, dict) else None
        rows.append((item["id"], name, image))
    if not rows:
        raise ValueError("Supercell no devolvió cartas reconocibles.")
    with store.db(write=True) as db:
        db.executemany("""
            INSERT INTO card_catalog(id,name_en,image) VALUES (?,?,?)
            ON CONFLICT(id) DO UPDATE SET name_en=excluded.name_en,
                image=COALESCE(excluded.image,card_catalog.image)
        """, rows)


def refresh_translations(store):
    response = requests.get(TRANSLATION_SOURCE, timeout=(3, 5), allow_redirects=False)
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError("RoyaleAPI no devolvió el listado.")
    entries = response.json()
    if not isinstance(entries, list) or not entries:
        raise ValueError("El catálogo de traducciones está vacío.")
    rows = []
    for entry in entries:
        if not isinstance(entry, dict) or type(entry.get("id")) is not int or entry["id"] <= 0:
            continue
        parts = entry.get("_lang")
        names = parts.get("name") if isinstance(parts, dict) else None
        spanish = card_name(names.get("es")) if isinstance(names, dict) else ""
        english = card_name(entry.get("name"))
        if spanish and english:
            rows.append((entry["id"], english, spanish))
    if not rows:
        raise ValueError("RoyaleAPI no devolvió traducciones reconocibles.")
    with store.db(write=True) as db:
        db.executemany("""
            INSERT INTO card_catalog(id,name_en,name_es) VALUES (?,?,?)
            ON CONFLICT(id) DO UPDATE SET name_es=excluded.name_es
        """, rows)


def shown_name(card):
    return card["custom_name"] or card["name_es"] or card["name_en"]


def rows_for_admin(db, search):
    query = search_key(search)
    rows = []
    for row in db.execute("SELECT * FROM card_catalog"):
        card = dict(row, name=shown_name(row))
        values = (str(card["id"]), card["name_en"], card["name_es"] or "", card["name"])
        if query and not any(query in search_key(value) for value in values):
            continue
        rows.append(card)
    return sorted(rows, key=lambda card: (search_key(card["name"]), card["id"]))


def translate_decks(db, decks):
    cards = [card for deck in decks for card in deck["cards"]]
    ids = sorted({card["id"] for card in cards})
    if not ids:
        return
    marks = ",".join("?" for _ in ids)
    matches = {row["id"]: row for row in db.execute(f"SELECT * FROM card_catalog WHERE id IN ({marks})", ids)}
    for card in cards:
        match = matches.get(card["id"])
        if match:
            card["name"] = shown_name(match)
            card["image"] = card["image"] or match["image"]
