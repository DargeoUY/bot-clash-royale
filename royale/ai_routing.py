"""Provider order and credentials for one clan's AI service."""

import hashlib
import hmac
import json
from dataclasses import dataclass, field

from .ai_providers import DEFAULT_PROVIDER, PROVIDERS

SOURCES = {"general", "propia"}


@dataclass(frozen=True)
class Route:
    provider: str
    source: str
    key: str = field(repr=False)
    fingerprint: str
    reservation: int
    automatic: bool


def validate_chain(values, *, allowed_sources=SOURCES):
    chain = []
    for value in values:
        provider, _, source = value.partition(":")
        if provider not in PROVIDERS or source not in allowed_sources or value in chain:
            raise ValueError("Elegí rutas de IA válidas y distintas.")
        chain.append(value)
    return chain


def routes(db, store, cfg, clan, *, now, attempted):
    policy = db.execute("SELECT * FROM ai_clan_routing WHERE clan=?", (clan,)).fetchone()
    if policy and policy["mode"] != "inherit":
        chain = json.loads(policy["chain"])
    else:
        chain = [cfg.get("ai_provider", DEFAULT_PROVIDER) + ":general"]
        chain += json.loads(cfg.get("ai_backups", "[]"))
    automatic = len(chain) > 1
    candidates = []
    for entry in chain:
        if entry in attempted:
            continue
        provider, _, source = entry.partition(":")
        if provider not in PROVIDERS or source not in SOURCES:
            continue
        if source == "propia":
            row = db.execute("SELECT secret FROM ai_clan_keys WHERE clan=? AND provider=?", (clan, provider)).fetchone()
            key = store.crypto.decrypt(row["secret"]).decode() if row else ""
        else:
            key = cfg.get(f"{provider}_key", "")
        if not key:
            candidates.append(f"Falta la clave de {PROVIDERS[provider].label} en el panel de IA.")
            continue
        fingerprint = hmac.new(store.identity_key, f"ai-quota:{provider}:{key}".encode(), hashlib.sha256).hexdigest()
        if automatic and db.execute("SELECT 1 FROM ai_key_cooldowns WHERE fingerprint=? AND until>?",
                                    (fingerprint, now)).fetchone():
            candidates.append(f"{PROVIDERS[provider].label} alcanzó su límite de uso. Probá más tarde.")
            continue
        paid = source == "general" and (provider == DEFAULT_PROVIDER or cfg.get(f"{provider}_paid") == "1")
        candidates.append(Route(provider, source, key, fingerprint, PROVIDERS[provider].reserve() if paid else 0, automatic))
    return candidates, policy["budget"] if policy else None
