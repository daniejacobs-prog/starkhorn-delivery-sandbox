"""Configuration loading and local paths."""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

KEYCHAIN_SERVICE = "mailindex-anthropic"


def data_dir() -> Path:
    """Where the database, config and logs live. Created with owner-only access."""
    override = os.environ.get("MAILINDEX_HOME")
    if override:
        path = Path(override).expanduser()
    elif sys.platform == "darwin":
        path = Path.home() / "Library" / "Application Support" / "StarkhornMailIndex"
    else:
        path = Path.home() / ".mailindex"
    path.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        path.chmod(0o700)
    return path


@dataclass
class Customer:
    name: str
    folders: list[str] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)
    weight: int = 1  # stakeholder importance in the priority score (0 to 2)


@dataclass
class Config:
    tenant_id: str = ""
    client_id: str = ""
    exclude_folders: list[str] = field(default_factory=list)
    priority_folders: list[str] = field(default_factory=list)
    backfill_days: int = 0
    calendar_days_back: int = 14
    calendar_days_ahead: int = 30
    my_name: str = ""
    my_addresses: list[str] = field(default_factory=list)
    internal_name: str = "Internal"
    internal_domains: list[str] = field(default_factory=list)
    key_people: list[str] = field(default_factory=list)  # names or addresses that add stakeholder weight
    model: str = "claude-opus-5-5"
    effort: str = "medium"
    max_chars_per_email: int = 20000
    max_chars_per_unit: int = 60000
    max_chars_per_attachment: int = 15000
    concurrency: int = 4
    daily_cap_usd: float = 20.0
    run_recent_days: int = 7
    price_input_per_mtok: float = 4.0
    price_output_per_mtok: float = 20.0
    board_days: int = 60
    escalate_after_days: int = 5
    port: int = 8765
    noise_sender_patterns: list[str] = field(default_factory=list)
    keep_sender_patterns: list[str] = field(default_factory=list)
    customers: list[Customer] = field(default_factory=list)

    @property
    def my_addresses_lower(self) -> set[str]:
        return {a.lower() for a in self.my_addresses}

    def customer_weight(self, name: str | None) -> int:
        if not name:
            return 0
        if name == self.internal_name:
            return 0
        for c in self.customers:
            if c.name == name:
                return c.weight
        return 1


def config_path() -> Path:
    return data_dir() / "config.toml"


def write_example_config() -> Path:
    target = config_path()
    if not target.exists():
        example = resources.files("mailindex").joinpath("config.example.toml")
        with resources.as_file(example) as src:
            shutil.copyfile(src, target)
        target.chmod(0o600)
    return target


def load_config(path: Path | None = None) -> Config:
    path = path or config_path()
    if not path.exists():
        raise SystemExit(f"No config at {path}. Run 'mailindex init' first.")
    with path.open("rb") as fh:
        raw = tomllib.load(fh)
    g, me, internal = raw.get("graph", {}), raw.get("me", {}), raw.get("internal", {})
    a, att, plan = raw.get("anthropic", {}), raw.get("attachments", {}), raw.get("planning", {})
    noise = raw.get("noise", {})
    d = Config()
    return Config(
        tenant_id=g.get("tenant_id", ""),
        client_id=g.get("client_id", ""),
        exclude_folders=list(g.get("exclude_folders", d.exclude_folders)),
        priority_folders=list(g.get("priority_folders", [])),
        backfill_days=int(g.get("backfill_days", 0)),
        calendar_days_back=int(g.get("calendar_days_back", d.calendar_days_back)),
        calendar_days_ahead=int(g.get("calendar_days_ahead", d.calendar_days_ahead)),
        my_name=me.get("name", ""),
        my_addresses=list(me.get("addresses", [])),
        internal_name=internal.get("name", "Internal"),
        internal_domains=[x.lower() for x in internal.get("domains", [])],
        key_people=[x.lower() for x in plan.get("key_people", [])],
        model=a.get("model", d.model),
        effort=a.get("effort", d.effort),
        max_chars_per_email=int(a.get("max_chars_per_email", d.max_chars_per_email)),
        max_chars_per_unit=int(a.get("max_chars_per_request", d.max_chars_per_unit)),
        max_chars_per_attachment=int(att.get("max_chars_per_attachment", d.max_chars_per_attachment)),
        concurrency=int(a.get("concurrency", d.concurrency)),
        daily_cap_usd=float(a.get("daily_cap_usd", d.daily_cap_usd)),
        run_recent_days=int(a.get("run_recent_days", d.run_recent_days)),
        price_input_per_mtok=float(a.get("price_input_per_mtok", d.price_input_per_mtok)),
        price_output_per_mtok=float(a.get("price_output_per_mtok", d.price_output_per_mtok)),
        board_days=int(plan.get("board_days", d.board_days)),
        escalate_after_days=int(plan.get("escalate_after_days", d.escalate_after_days)),
        port=int(raw.get("dashboard", {}).get("port", d.port)),
        noise_sender_patterns=[p.lower() for p in noise.get("sender_patterns", [])],
        keep_sender_patterns=[p.lower() for p in noise.get("keep_sender_patterns", [])],
        customers=[
            Customer(
                name=c["name"],
                folders=list(c.get("folders", [])),
                domains=[x.lower() for x in c.get("domains", [])],
                weight=int(c.get("weight", 1)),
            )
            for c in raw.get("customers", [])
        ],
    )


def anthropic_api_key() -> str | None:
    """Environment first, then the macOS Keychain. None lets the SDK resolve an
    'ant auth login' profile instead."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if key:
        return key
    if sys.platform == "darwin":
        try:
            out = subprocess.run(
                ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return None
