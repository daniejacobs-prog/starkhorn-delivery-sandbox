"""Operations: logging, backups and the 'doctor' health check."""

from __future__ import annotations

import logging
import shutil
import sqlite3
import sys
from datetime import UTC, date, datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import Config, anthropic_api_key, config_path, data_dir

BACKUPS_KEPT = 3  # on the same disk; Time Machine provides off-disk history


# ---------- logging ----------


def setup_logging(verbose: bool = False) -> logging.Logger:
    """Rotating log file in the data folder (5 x 5 MB) plus the terminal."""
    log = logging.getLogger("mailindex")
    if log.handlers:
        return log
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    logs = data_dir() / "logs"
    logs.mkdir(exist_ok=True)
    fh = RotatingFileHandler(logs / "mailindex.log", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(fh)
    if sys.stdout.isatty():  # launchd captures stdout in files that never rotate
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(logging.Formatter("%(message)s"))
        log.addHandler(sh)
    return log


# ---------- backups ----------


def backup(conn: sqlite3.Connection, force: bool = False) -> Path | None:
    """Consistent online copy of the database (SQLite backup API), once a day, last 7 kept.
    Backups hold the same confidential data as the database and get the same protection."""
    folder = data_dir() / "backups"
    folder.mkdir(exist_ok=True)
    folder.chmod(0o700)
    target = folder / f"mailindex-{date.today().isoformat()}.db"
    if target.exists() and not force:
        return None
    tmp = target.with_suffix(".tmp")
    dest = sqlite3.connect(tmp)
    try:
        conn.backup(dest)
    finally:
        dest.close()
    tmp.chmod(0o600)
    tmp.replace(target)
    for old in sorted(folder.glob("mailindex-*.db"))[:-BACKUPS_KEPT]:
        old.unlink()
    return target


# ---------- doctor ----------


class Check:
    def __init__(self):
        self.results: list[tuple[bool, str, str]] = []

    def __call__(self, ok: bool, what: str, fix: str = "") -> bool:
        self.results.append((ok, what, fix))
        return ok

    def report(self) -> str:
        lines = [
            f"{'OK  ' if ok else 'FAIL'} {what}" + ("" if ok or not fix else f"\n     fix: {fix}")
            for ok, what, fix in self.results
        ]
        failed = sum(not ok for ok, _, _ in self.results)
        lines.append(f"\n{len(self.results) - failed} passed, {failed} failed.")
        return "\n".join(lines)

    @property
    def ok(self) -> bool:
        return all(ok for ok, _, _ in self.results)


def doctor(cfg: Config | None, conn: sqlite3.Connection | None, client=None, online: bool = True) -> Check:
    """Checks every part of the setup and says how to fix what fails."""
    c = Check()
    c(sys.version_info >= (3, 11), f"Python {sys.version.split()[0]}", "Install Python 3.11 or later")
    d = data_dir()
    private = [p for p in (d / "mailindex.db", d / "config.toml", d / "backups") if p.exists()]
    loose = [p.name for p in private if p.stat().st_mode & 0o077]
    c(not loose, "Database, config and backups are owner-only", f"chmod go-rwx in '{d}' for: {', '.join(loose)}")
    c(cfg is not None, f"Configuration found ({config_path()})", "Run 'mailindex init' and edit config.toml")
    if cfg is None:
        return c
    c(
        bool(cfg.tenant_id and cfg.client_id),
        "Tenant and client IDs set",
        "Run scripts/register-entra-app.sh or follow README step 1, then edit config.toml",
    )
    c(
        bool(cfg.my_addresses) and "you@yourcompany.co.uk" not in cfg.my_addresses,
        "Your addresses configured",
        "Set [me] addresses in config.toml",
    )
    c(bool(cfg.customers), f"{len(cfg.customers)} customers configured", "Add [[customers]] blocks to config.toml")

    if conn is not None:
        c(
            conn.execute("PRAGMA quick_check").fetchone()[0] == "ok",
            "Database integrity",
            "Restore the latest file from the backups folder",
        )
        try:
            conn.execute("SELECT * FROM search LIMIT 0")
            c(True, "Full-text search (FTS5) available")
        except sqlite3.OperationalError:
            c(False, "Full-text search (FTS5) available", "Use Python from python.org or Homebrew (SQLite with FTS5)")
        last = conn.execute("SELECT finished_at FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        if last:
            age = datetime.now(UTC) - datetime.fromisoformat(last[0])
            c(
                age < timedelta(hours=2),
                f"Last run {age.total_seconds() / 3600:.1f} hours ago",
                "Check the launchd jobs: mailindex install-launchd --load; see logs/run.err",
            )
        for f in conn.execute("SELECT path, last_error FROM folders WHERE last_error IS NOT NULL"):
            c(False, f"Folder '{f['path']}' synced", f"Last error: {f['last_error']}")

    free = shutil.disk_usage(d).free / 1e9
    c(free > 2, f"Free disk space {free:.1f} GB", "Free some disk space; attachments and backups need room")
    c(
        bool(anthropic_api_key()) or Path.home().joinpath(".config", "anthropic").exists(),
        "Anthropic API key available (Keychain, environment or 'ant auth login')",
        "security add-generic-password -s mailindex-anthropic -a api -w",
    )

    if online and client is not None and cfg.tenant_id:
        try:
            folders = client.list_folders()
            c(True, f"Microsoft 365 sign-in works ({len(folders)} folders visible)")
            names = {f["displayName"].lower() for f in folders}
            for p in cfg.priority_folders:
                c(p.lower() in names, f"Priority folder '{p}' exists", "Check the folder name in config.toml")
            for cust in cfg.customers:
                for fname in cust.folders:
                    c(fname.lower() in names, f"Customer folder '{fname}' exists", "Check folder names in config.toml")
        except SystemExit as exc:
            c(False, "Microsoft 365 sign-in works", str(exc))
        except Exception as exc:  # network, consent or permission problems
            c(False, "Microsoft 365 reachable", f"{type(exc).__name__}: {exc}"[:200])

    if sys.platform == "darwin":
        agents = Path.home() / "Library" / "LaunchAgents"
        c(
            (agents / "uk.co.starkhorn.mailindex.run.plist").exists(),
            "Scheduled run installed",
            "mailindex install-launchd --load",
        )
    return c
