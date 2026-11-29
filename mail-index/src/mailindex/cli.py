"""Command line: mailindex init | login | sync | extract | run | serve | status | install-launchd"""

from __future__ import annotations

import argparse
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

from . import autoclose, db, extract, graph, sync, web
from .config import data_dir, load_config, write_example_config

LABEL_RUN = "uk.co.starkhorn.mailindex.run"
LABEL_WEB = "uk.co.starkhorn.mailindex.web"


def cmd_init(_args) -> None:
    path = write_example_config()
    db.connect().close()
    print(f"Data directory: {data_dir()}")
    print(f"Edit your configuration: {path}")


def cmd_login(_args) -> None:
    cfg = load_config()
    user = graph.login(cfg)
    print(f"Signed in as {user}.")


def _client(cfg):
    return graph.GraphClient(lambda: graph.access_token(cfg))


def cmd_sync(args) -> None:
    cfg = load_config()
    conn = db.connect()
    started = db.now_iso()
    totals = sync.sync_all(conn, cfg, _client(cfg), full=args.full)
    closed = autoclose.close_replied(conn)
    db.log_run(conn, "sync", started, f"{totals} closed={closed}")
    print(f"Synced {totals['folders']} folders: {totals['upserted']} new or changed, "
          f"{totals['removed']} removed. Auto-closed {closed} replied items.")


def cmd_extract(args) -> None:
    cfg = load_config()
    conn = db.connect()
    since = args.since_days if args.since_days is not None else cfg.extract_since_days
    rows = extract.pending_rows(conn, since, args.limit)
    est = extract.estimate(cfg, rows)
    print(f"{est['emails']} emails to analyse (last {since} days). Estimated "
          f"{est['input_tokens']:,} input and {est['output_tokens']:,} output tokens, "
          f"about USD {est['usd']} at the configured prices.")
    if args.dry_run or not rows:
        return
    if not args.yes and est["usd"] > args.confirm_over and sys.stdin.isatty():
        if input(f"Proceed? Estimated cost is above USD {args.confirm_over}. [y/N] ").strip().lower() != "y":
            print("Cancelled.")
            return
    started = db.now_iso()
    stats = extract.run_extraction(conn, cfg, since, args.limit)
    closed = autoclose.close_replied(conn)
    db.log_run(conn, "extract", started, f"{stats} closed={closed}")
    print(f"Analysed {stats['processed']} emails, found {stats['items']} items "
          f"({stats['errors']} errors, {stats['refused']} declined). Auto-closed {closed}.")


def cmd_run(args) -> None:
    """Scheduled job: sync, then analyse new mail within the configured window."""
    cfg = load_config()
    conn = db.connect()
    started = db.now_iso()
    totals = sync.sync_all(conn, cfg, _client(cfg))
    stats = extract.run_extraction(conn, cfg, cfg.extract_since_days, args.limit)
    closed = autoclose.close_replied(conn)
    db.log_run(conn, "run", started, f"sync={totals} extract={stats} closed={closed}")
    print(f"{db.now_iso()} sync={totals} extract={stats} closed={closed}", flush=True)


def cmd_serve(args) -> None:
    cfg = load_config()
    port = args.port or cfg.port
    if args.open:
        subprocess.Popen(["open", f"http://127.0.0.1:{port}"]) if sys.platform == "darwin" else None
    web.serve(port)


def cmd_status(_args) -> None:
    conn = db.connect()
    m = conn.execute(
        """SELECT COUNT(*) total, SUM(extraction_status='pending') pending,
                  SUM(extraction_status='done') done, SUM(extraction_status='noise') noise,
                  SUM(extraction_status IN ('error','refused')) failed FROM messages WHERE deleted=0"""
    ).fetchone()
    t = conn.execute(
        "SELECT status, COUNT(*) n FROM tasks GROUP BY status ORDER BY status"
    ).fetchall()
    print(f"Emails: {m['total']} (analysed {m['done'] or 0}, pending {m['pending'] or 0}, "
          f"notifications {m['noise'] or 0}, failed {m['failed'] or 0})")
    print("Tasks: " + ", ".join(f"{r['status']} {r['n']}" for r in t))
    for r in conn.execute("SELECT kind, finished_at, detail FROM runs ORDER BY id DESC LIMIT 3"):
        print(f"  {r['finished_at']} {r['kind']}: {r['detail']}")


def cmd_install_launchd(args) -> None:
    if sys.platform != "darwin":
        raise SystemExit("install-launchd is for macOS.")
    exe = shutil.which("mailindex") or str(Path(sys.argv[0]).resolve())
    agents = Path.home() / "Library" / "LaunchAgents"
    agents.mkdir(parents=True, exist_ok=True)
    logs = data_dir() / "logs"
    logs.mkdir(exist_ok=True)
    jobs = {
        LABEL_RUN: {"Label": LABEL_RUN, "ProgramArguments": [exe, "run"],
                    "StartInterval": args.interval_minutes * 60, "RunAtLoad": True,
                    "StandardOutPath": str(logs / "run.log"), "StandardErrorPath": str(logs / "run.err")},
        LABEL_WEB: {"Label": LABEL_WEB, "ProgramArguments": [exe, "serve"],
                    "KeepAlive": True, "RunAtLoad": True,
                    "StandardOutPath": str(logs / "web.log"), "StandardErrorPath": str(logs / "web.err")},
    }
    for label, spec in jobs.items():
        path = agents / f"{label}.plist"
        with path.open("wb") as fh:
            plistlib.dump(spec, fh)
        print(f"Wrote {path}")
        if args.load:
            uid = subprocess.run(["id", "-u"], capture_output=True, text=True).stdout.strip()
            subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(path)], capture_output=True)
            subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(path)], check=False)
            print(f"Loaded {label}")
    if not args.load:
        print("Run again with --load to start them.")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="mailindex", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create the data directory and config").set_defaults(fn=cmd_init)
    sub.add_parser("login", help="sign in to Microsoft 365 (device code)").set_defaults(fn=cmd_login)
    s = sub.add_parser("sync", help="pull new and changed mail")
    s.add_argument("--full", action="store_true", help="ignore saved delta links and resync")
    s.set_defaults(fn=cmd_sync)
    e = sub.add_parser("extract", help="identify customers, categories and tasks")
    e.add_argument("--since-days", type=int, default=None)
    e.add_argument("--limit", type=int, default=None)
    e.add_argument("--dry-run", action="store_true", help="estimate only, no model calls")
    e.add_argument("--yes", action="store_true", help="skip the cost confirmation")
    e.add_argument("--confirm-over", type=float, default=5.0, help="ask before spending more than this (USD)")
    e.set_defaults(fn=cmd_extract)
    r = sub.add_parser("run", help="scheduled job: sync + extract + auto-close")
    r.add_argument("--limit", type=int, default=500, help="max emails analysed per run")
    r.set_defaults(fn=cmd_run)
    v = sub.add_parser("serve", help="start the dashboard")
    v.add_argument("--port", type=int, default=None)
    v.add_argument("--open", action="store_true")
    v.set_defaults(fn=cmd_serve)
    sub.add_parser("status", help="counts and recent runs").set_defaults(fn=cmd_status)
    li = sub.add_parser("install-launchd", help="schedule runs and keep the dashboard up (macOS)")
    li.add_argument("--interval-minutes", type=int, default=30)
    li.add_argument("--load", action="store_true")
    li.set_defaults(fn=cmd_install_launchd)
    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
