import base64
import hashlib
import re
from urllib.parse import urlencode

import requests

AUTHORIZE = "https://discord.com/oauth2/authorize"
API = "https://discord.com/api/v10"


def configured(cfg):
    origin = cfg.get("public_url", "")
    return bool(re.fullmatch(r"https://[^/?#]+", origin)
                and re.fullmatch(r"[0-9]{16,22}", cfg.get("discord_app", ""))
                and cfg.get("discord_oauth_secret"))


def configuration_message(cfg):
    if not re.fullmatch(r"https://[^/?#]+", cfg.get("public_url", "")):
        return "En Superadmin falta la URL pública HTTPS del panel."
    if not re.fullmatch(r"[0-9]{16,22}", cfg.get("discord_app", "")):
        return "En Superadmin falta el ID de la aplicación de Discord."
    if not cfg.get("discord_oauth_secret"):
        return "En Superadmin falta el Client Secret de OAuth2 de Discord."
    return "En el portal de Discord registrá esta URL de redirección: " + callback_url(cfg)


def callback_url(cfg):
    return cfg["public_url"] + "/auth/discord/callback"


def authorization_url(cfg, state, verifier):
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return AUTHORIZE + "?" + urlencode({
        "client_id": cfg["discord_app"], "response_type": "code", "scope": "identify",
        "redirect_uri": callback_url(cfg), "state": state, "code_challenge": challenge,
        "code_challenge_method": "S256",
    })


def discord_identity(cfg, code, verifier):
    token = requests.post(API + "/oauth2/token", data={
        "client_id": cfg["discord_app"], "client_secret": cfg["discord_oauth_secret"],
        "grant_type": "authorization_code", "code": code, "redirect_uri": callback_url(cfg),
        "code_verifier": verifier,
    }, timeout=(2, 4), allow_redirects=False)
    if token.status_code != 200:
        raise ValueError("Discord rechazó la autorización.")
    bearer = token.json().get("access_token")
    if not isinstance(bearer, str) or not bearer or len(bearer) > 2048:
        raise ValueError("Discord no devolvió una sesión válida.")
    profile = requests.get(API + "/users/@me", headers={"Authorization": f"Bearer {bearer}"},
                           timeout=(2, 4), allow_redirects=False)
    if profile.status_code != 200:
        raise ValueError("No pude identificar tu cuenta de Discord.")
    identity = profile.json().get("id", "")
    if not isinstance(identity, str) or not re.fullmatch(r"[0-9]{16,22}", identity):
        raise ValueError("Discord no devolvió una cuenta válida.")
    return identity
