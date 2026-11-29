"""Configuration loading and local paths."""

from __future__ import annotations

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
    try:
        path.chmod(0o700)
    except OSError:
        pass
    return path


@dataclass
class Customer:
    name: str
    folders: list[str] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)


@dataclass
class Config:
    tenant_id: str
    client_id: str
    exclude_folders: list[str]
    backfill_days: int
    my_name: str
    my_addresses: list[str]
    internal_name: str
    internal_domains: list[str]
    model: str
    effort: str
    extract_since_days: int
    max_body_chars: int
    concurrency: int
    price_input_per_mtok: float
    price_output_per_mtok: float
    port: int
    noise_sender_patterns: list[str]
    keep_sender_patterns: list[str]
    customers: list[Customer]
    priority_folders: list[str] = field(default_factory=list)
    store_attachment_files: bool = True
    max_attachment_chars: int = 15000
    max_total_attachment_chars: int = 40000

    @property
    def my_addresses_lower(self) -> set[str]:
        return {a.lower() for a in self.my_addresses}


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
    g = raw.get("graph", {})
    me = raw.get("me", {})
    internal = raw.get("internal", {})
    a = raw.get("anthropic", {})
    noise = raw.get("noise", {})
    customers = [
        Customer(
            name=c["name"],
            folders=list(c.get("folders", [])),
            domains=[d.lower() for d in c.get("domains", [])],
        )
        for c in raw.get("customers", [])
    ]
    return Config(
        tenant_id=g.get("tenant_id", ""),
        client_id=g.get("client_id", ""),
        exclude_folders=list(g.get("exclude_folders", [])),
        backfill_days=int(g.get("backfill_days", 0)),
        my_name=me.get("name", ""),
        my_addresses=list(me.get("addresses", [])),
        internal_name=internal.get("name", "Internal"),
        internal_domains=[d.lower() for d in internal.get("domains", [])],
        model=a.get("model", "claude-opus-5-5"),
        effort=a.get("effort", "medium"),
        extract_since_days=int(a.get("extract_since_days", 0)),
        max_body_chars=int(a.get("max_body_chars", 20000)),
        concurrency=int(a.get("concurrency", 4)),
        price_input_per_mtok=float(a.get("price_input_per_mtok", 4.0)),
        price_output_per_mtok=float(a.get("price_output_per_mtok", 20.0)),
        port=int(raw.get("dashboard", {}).get("port", 8765)),
        noise_sender_patterns=[p.lower() for p in noise.get("sender_patterns", [])],
        keep_sender_patterns=[p.lower() for p in noise.get("keep_sender_patterns", [])],
        customers=customers,
        priority_folders=list(g.get("priority_folders", [])),
        store_attachment_files=bool(raw.get("attachments", {}).get("store_files", True)),
        max_attachment_chars=int(raw.get("attachments", {}).get("max_chars_per_attachment", 15000)),
        max_total_attachment_chars=int(raw.get("attachments", {}).get("max_chars_per_email", 40000)),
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
                capture_output=True, text=True, check=False, timeout=10,
            )
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return None
