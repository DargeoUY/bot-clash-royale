"""Verify public authentication challenges with Cloudflare Turnstile."""

import hashlib
import re
import time

import requests

ORIGIN = "https://challenges.cloudflare.com"
TOKEN_FIELD = "cf-turnstile-response"
HOSTNAME = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
                      r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
KEY = re.compile(r"[A-Za-z0-9_-]{8,128}")
INVALID = "Completá la verificación de seguridad y volvé a intentar."
UNAVAILABLE = "La verificación de seguridad no está disponible en este momento. Probá en unos minutos."


def required(settings, action):
    login = settings.get("turnstile_login") == "1"
    register = settings.get("turnstile_register") == "1"
    if action == "discord":
        return login or register
    return login if action == "login" else register


def configuration(form, current):
    site_key = form.get("turnstile_site_key", "").strip()
    secret = form.get("turnstile_secret", "").strip()
    if not secret and form.get("clear_turnstile_secret") != "1":
        secret = current.get("turnstile_secret", "")
    hostname = form.get("turnstile_hostname", "").strip().lower()
    login = form.get("turnstile_login") == "1"
    register = form.get("turnstile_register") == "1"
    if hostname and not HOSTNAME.fullmatch(hostname):
        raise ValueError("Ingresá solo el dominio de Turnstile, sin https, puerto ni ruta.")
    if (site_key and not KEY.fullmatch(site_key)) or (secret and not KEY.fullmatch(secret)):
        raise ValueError("Revisá el formato de las claves de Turnstile.")
    if (login or register) and not (site_key and secret and hostname):
        raise ValueError("Guardá el dominio y las dos claves para activar Turnstile.")
    return {"turnstile_site_key": site_key, "turnstile_secret": secret, "turnstile_hostname": hostname,
            "turnstile_login": "1" if login else "", "turnstile_register": "1" if register else ""}


def validate(store, settings, token, action):
    if not token or len(token) > 2048:
        return INVALID, 400
    if not settings.get("turnstile_secret") or not settings.get("turnstile_hostname"):
        return UNAVAILABLE, 503
    digest = "turnstile:" + hashlib.sha256(token.encode()).hexdigest()
    now = int(time.time())
    with store.db() as db:
        if db.execute("SELECT 1 FROM login_limits WHERE scope=? AND expires>?", (digest, now)).fetchone():
            return INVALID, 400
    try:
        response = requests.post(ORIGIN + "/turnstile/v0/siteverify",
                                 data={"secret": settings["turnstile_secret"], "response": token},
                                 timeout=(2, 4), allow_redirects=False)
        if response.status_code != 200:
            return UNAVAILABLE, 503
        result = response.json()
    except (requests.RequestException, ValueError):
        return UNAVAILABLE, 503

    if not isinstance(result, dict):
        return UNAVAILABLE, 503
    if result.get("success") is not True:
        errors = result.get("error-codes")
        if isinstance(errors, list) and any(
                code in errors for code in ("internal-error", "invalid-input-secret", "missing-input-secret")):
            return UNAVAILABLE, 503
        return INVALID, 400
    if result.get("action") != action or result.get("hostname") != settings["turnstile_hostname"]:
        return INVALID, 400

    # Cloudflare can accept two concurrent validations before redemption propagates.
    return None if consume(store, digest, 300) else (INVALID, 400)


def consume(store, key, lifetime):
    now = int(time.time())
    with store.db(write=True) as db:
        return db.execute("""
            INSERT INTO login_limits(scope,count,expires) VALUES (?,1,?)
            ON CONFLICT(scope) DO UPDATE SET expires=excluded.expires WHERE expires<=?
        """, (key, now + lifetime, now)).rowcount == 1
