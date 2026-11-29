"""Rule-based customer resolution and optional noise filtering (no model call)."""

from __future__ import annotations

from collections import Counter

from .config import Config


def _domain(addr: str) -> str:
    return addr.rsplit("@", 1)[-1].lower() if "@" in addr else ""


def resolve_customer(cfg: Config, folder: dict, from_addr: str, other_addrs: list[str]) -> tuple[str | None, str]:
    """Return (customer, source).

    Order: your own client-tenant address on the message (decisive even when mail is
    misfiled into another client's folder), then the folder, then participant domains,
    then internal."""
    participants = [a.lower() for a in [from_addr, *other_addrs] if a]
    for addr in participants:
        if addr in cfg.my_addresses_lower:
            for c in cfg.customers:
                if _domain(addr) in c.domains:
                    return c.name, "address"

    path_parts = [p.lower() for p in folder.get("path", folder.get("displayName", "")).split("/")]
    for c in cfg.customers:
        if any(f.lower() in path_parts for f in c.folders):
            return c.name, "folder"

    domains = Counter(_domain(a) for a in participants)
    best: tuple[int, str] | None = None
    for c in cfg.customers:
        hits = sum(domains[d] for d in c.domains)
        if hits and (best is None or hits > best[0]):
            best = (hits, c.name)
    if best:
        return best[1], "domain"

    mine = cfg.my_addresses_lower
    outsiders = [a for a in participants if a not in mine and _domain(a) not in cfg.internal_domains]
    if participants and not outsiders:
        return cfg.internal_name, "internal"
    return None, "none"


def is_noise(cfg: Config, from_addr: str) -> bool:
    if not cfg.noise_sender_patterns:
        return False
    sender = (from_addr or "").lower()
    if any(p in sender for p in cfg.keep_sender_patterns):
        return False
    return any(p in sender for p in cfg.noise_sender_patterns)
