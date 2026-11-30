import fcntl
import logging
import os
import sqlite3
import threading
import time

import requests

from app import app
from royale.discord_gateway import run_gateway
from royale.platforms import run_job
from royale import card_catalog, clan_trends, missions, reports, rewards, suggestions, tournament_discord, tournaments
from royale.sync import ClashAPI, Deferred, sample

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)
store = app.extensions["royale"]

def jobs():
    while True:
        try:
            if run_job(store):
                continue
        except Exception:
            log.exception("Falló el procesamiento de una tarea de Discord.")
        time.sleep(2)

def mission_jobs():
    while True:
        try:
            missions.evaluate(store)
            missions.deliver(store)
        except Exception:
            log.exception("Falló el procesamiento de las misiones.")
        time.sleep(30)



def report_jobs():
    next_check = 0
    while True:
        try:
            now = time.monotonic()
            if now >= next_check:
                reports.evaluate(store)
                rewards.evaluate(store, int(time.time()))
                next_check = now + 120
            suggestions.deliver(store)
            reports.deliver(store)
        except Exception:
            log.exception("Falló el procesamiento de los avisos del clan.")
        time.sleep(15)


def tournament_jobs(api):
    while True:
        try:
            tournaments.poll(store, api)
        except Exception:
            log.exception("Falló el seguimiento de torneos.")
        time.sleep(1)


def tournament_delivery():
    while True:
        try:
            tournament_discord.deliver(store)
        except Exception:
            log.exception("Falló la publicación de torneos.")
        time.sleep(10)


def refresh_catalog(api, have_keys, due, now):
    sources = [("RoyaleAPI", lambda: card_catalog.refresh_translations(store))]
    if have_keys:
        sources.insert(0, ("Supercell", lambda: card_catalog.refresh_official(store, api, now + 15)))
    for source, refresh in sources:
        if now < due.get(source, 0):
            continue
        try:
            refresh()
        except (Deferred, requests.RequestException, ValueError, sqlite3.Error):
            log.warning("No se pudo actualizar el catálogo de cartas de %s.", source)
            due[source] = now + 3600
        else:
            due[source] = now + 86400


def main():
    with open(store.path + ".worker.lock", "a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Ya hay un sincronizador trabajando con esta base.")
        threading.Thread(target=jobs, name="discord-jobs", daemon=True).start()
        threading.Thread(target=run_gateway, args=(store,), name="discord-gateway", daemon=True).start()
        threading.Thread(target=mission_jobs, name="mission-jobs", daemon=True).start()
        threading.Thread(target=report_jobs, name="clan-reports", daemon=True).start()
        base = os.getenv("ROYALE_API_BASE", "https://api.clashroyale.com/v1")
        api = ClashAPI((), 3, base)
        threading.Thread(target=tournament_jobs, args=(api,), name="tournament-poll", daemon=True).start()
        threading.Thread(target=tournament_delivery, name="tournament-discord", daemon=True).start()
        previous = None
        card_refresh_due = {}
        rank_due = {}
        while True:
            start = time.monotonic()
            try:
                cfg = store.get_settings()
                tokens = (cfg.get("royale_key", ""), *(secret for _, secret in store.get_royale_keys()))
                current = (tokens, int(cfg.get("royale_rate") or 3))
                if current != previous:
                    if previous is not None and tokens != previous[0]:
                        card_refresh_due.pop("Supercell", None)
                    api.configure(*current)
                    previous = current
                refresh_catalog(api, any(tokens), card_refresh_due, start)
                clan_trends.refresh_rankings(store, api, rank_due, start + 18)
                sample(store, api, start + 287)
            except Exception:
                log.exception("La ronda de sincronización se interrumpió. Se reintentará.")
            time.sleep(max(1, start + 300 - time.monotonic()))

if __name__ == "__main__":
    main()
