"""mailindex: a local intelligence system for one Microsoft 365 mailbox.

Commands: init, login, doctor, sync, analyse, backfill, collect, run, brief, serve, open,
status, backup, install-launchd, uninstall-launchd
"""

from __future__ import annotations

import argparse
import logging
import os
import plistlib
import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

from . import analyse, assist, attachments, db, graph, ops, planning, sync
from .config import config_path, data_dir, load_config, write_example_config

LABELS = {
    "run": "uk.co.starkhorn.mailindex.run",
    "web": "uk.co.starkhorn.mailindex.web",
    "brief": "uk.co.starkhorn.mailindex.brief",
}


def _client(cfg):
    return graph.GraphClient(graph.TokenProvider(cfg))


def _log():
    return ops.setup_logging().info


def _ingest(conn, cfg, log=print) -> dict:
    """Mail, calendar and attachments, then the planning pass. No model calls."""
    client = _client(cfg)
    mail = sync.sync_mail(conn, cfg, client, log=log)
    try:
        events = sync.sync_calendar(conn, cfg, client)
    except Exception as exc:  # calendar is context, not critical
        log(f"  calendar sync failed: {exc}")
        events = 0
    att = attachments.ingest_pending(conn, cfg, client, log=log)
    return {"mail": mail, "events": events, "attachments": att}


def _plan(conn, cfg) -> dict:
    fu = planning.follow_up(conn, cfg)
    planning.rescore(conn, cfg)
    return fu


def cmd_init(_a):
    path = write_example_config()
    db.connect().close()
    print(f"Data folder: {data_dir()}\nEdit your configuration: {path}")


def cmd_login(_a):
    print(f"Signed in as {graph.login(load_config())}.")


def cmd_sync(_a):
    cfg, conn = load_config(), db.connect()
    with db.single_instance():
        started = db.now_iso()
        res = _ingest(conn, cfg)
        res["planning"] = _plan(conn, cfg)
        db.log_run(conn, "sync", started, str(res))
    print(res)


def cmd_analyse(a):
    cfg, conn = load_config(), db.connect()
    with db.single_instance():
        analyse.prepare(conn)
        units = analyse.build_units(conn, cfg, limit=a.limit)
        est = analyse.estimate(conn, cfg, units)
        print(
            f"{est['emails']} emails in {est['requests']} requests. Estimated {est['input_tokens']:,} input and "
            f"{est['output_tokens']:,} output tokens: about USD {est['usd_standard']} ({est['basis']})."
        )
        if a.dry_run or not units:
            return
        needs_ok = not a.yes and est["usd_standard"] > a.confirm_over and sys.stdin.isatty()
        if needs_ok and input(f"Proceed (above USD {a.confirm_over})? [y/N] ").strip().lower() != "y":
            return
        started = db.now_iso()
        stats = analyse.run_sync(conn, cfg, limit_units=a.limit, respect_cap=False)
        stats["planning"] = _plan(conn, cfg)
        db.log_run(conn, "analyse", started, str(stats))
    print(stats)


def cmd_backfill(a):
    cfg, conn = load_config(), db.connect()
    with db.single_instance():
        analyse.prepare(conn)
        units = analyse.build_units(conn, cfg, for_batch=True)
        est = analyse.estimate(conn, cfg, units)
        print(
            f"Backfill: {est['emails']} emails in {est['requests']} requests. Estimated about USD {est['usd_batch']} "
            f"at batch prices (USD {est['usd_standard']} at standard prices). Basis: {est['basis']}."
        )
        if a.dry_run or not units:
            return
        confirmed = a.yes or (
            sys.stdin.isatty() and input("Submit to the Message Batches API? [y/N] ").strip().lower() == "y"
        )
        if not confirmed:
            print("Cancelled.")
            return
        ids = analyse.submit_batches(conn, cfg)
    print(
        f"Submitted {len(ids)} batch(es). Results are collected automatically by 'mailindex run' "
        "(most batches finish within an hour; the limit is 24 hours)."
    )


def cmd_collect(_a):
    cfg, conn = load_config(), db.connect()
    with db.single_instance():
        res = analyse.collect_batches(conn, cfg)
        res["planning"] = _plan(conn, cfg)
    print(res)


def cmd_run(a):
    """The scheduled job: ingest, collect finished batches, analyse recent mail within the daily cap, plan.
    Each stage is isolated: a failure in one is logged and the others still run."""
    cfg, conn = load_config(), db.connect()
    log = _log()
    stages = [
        ("ingest", lambda: _ingest(conn, cfg, log=log)),
        ("batches", lambda: analyse.collect_batches(conn, cfg, log=log)),
        (
            "analysis",
            lambda: analyse.run_sync(conn, cfg, limit_units=a.limit, recent_days=cfg.run_recent_days, log=log),
        ),
        ("planning", lambda: _plan(conn, cfg)),
        ("backup", lambda: str(ops.backup(conn) or "already done today")),
    ]
    with db.single_instance():
        started = db.now_iso()
        res: dict[str, object] = {}
        for name, fn in stages:
            try:
                res[name] = fn()
            except (Exception, SystemExit) as exc:  # e.g. expired sign-in: later stages (backup) still run
                conn.rollback()
                res[name] = f"failed: {type(exc).__name__}: {exc}"[:300]
                logging.getLogger("mailindex").exception("stage %s failed", name)
        older = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE extraction_status = 'pending' AND deleted = 0"
        ).fetchone()[0]
        res["queued_for_backfill_or_next_run"] = older
        db.log_run(conn, "run", started, str(res))
    log(f"run finished: {res}")


def cmd_brief(a):
    cfg, conn = load_config(), db.connect()
    b = assist.brief(conn, cfg)
    print(assist.brief_text(b))
    if a.notify and sys.platform == "darwin":
        msg = f"{len(b['now'])} now, {len(b['overdue'])} overdue, {len(b['waiting_escalate'])} to chase"
        subprocess.run(
            ["osascript", "-e", f'display notification "{msg}" with title "Mail intelligence brief"'], check=False
        )


def cmd_serve(_a):
    from . import web

    web.serve(load_config())


def cmd_open(_a):
    from .web import dashboard_token

    cfg = load_config()
    webbrowser.open(f"http://127.0.0.1:{cfg.port}/login?t={dashboard_token()}")


def cmd_status(_a):
    conn = db.connect()
    m = conn.execute(
        """SELECT COUNT(*) total, SUM(extraction_status='done') done, SUM(extraction_status='pending') pending,
                  SUM(extraction_status='batched') batched, SUM(extraction_status='duplicate') dup,
                  SUM(extraction_status IN ('error','refused')) failed,
                  SUM(attachments_status='pending') att_pending FROM messages WHERE deleted=0"""
    ).fetchone()
    a = conn.execute("SELECT status, COUNT(*) n FROM attachments GROUP BY status ORDER BY n DESC").fetchall()
    s = conn.execute("SELECT status, COUNT(*) n FROM signals GROUP BY status ORDER BY n DESC").fetchall()
    cfg = load_config()
    spend = db.spend_today_usd(conn, cfg.price_input_per_mtok, cfg.price_output_per_mtok)
    print(
        f"Emails: {m['total']} (analysed {m['done'] or 0}, queued {m['pending'] or 0}, in batches {m['batched'] or 0}, "
        f"duplicates {m['dup'] or 0}, failed {m['failed'] or 0}, awaiting attachments {m['att_pending'] or 0})"
    )
    print("Attachments: " + (", ".join(f"{r['status']} {r['n']}" for r in a) or "none"))
    print("Signals: " + (", ".join(f"{r['status']} {r['n']}" for r in s) or "none"))
    print(
        f"Measured spend today on scheduled analysis, questions and drafts: USD {spend:.2f} "
        f"(cap {cfg.daily_cap_usd}); batch backfill spend is approved separately"
    )
    for f in conn.execute("SELECT path, last_error FROM folders WHERE last_error IS NOT NULL"):
        print(f"  folder error: {f['path']}: {f['last_error']}")
    for r in conn.execute("SELECT kind, finished_at, detail FROM runs ORDER BY id DESC LIMIT 3"):
        print(f"  {r['finished_at']} {r['kind']}: {r['detail'][:300]}")


def cmd_doctor(a):
    cfg = load_config() if config_path().exists() else None
    conn = db.connect()
    client = _client(cfg) if cfg and cfg.tenant_id and not a.offline else None
    check = ops.doctor(cfg, conn, client, online=not a.offline)
    print(check.report())
    if not check.ok:
        raise SystemExit(1)


def cmd_backup(_a):
    path = ops.backup(db.connect(), force=True)
    print(f"Backup written: {path}")


def cmd_uninstall_launchd(_a):
    uid = subprocess.run(["id", "-u"], capture_output=True, text=True).stdout.strip()
    for label in LABELS.values():
        path = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
        if path.exists():
            subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(path)], capture_output=True)
            path.unlink()
            print(f"Removed {label}")
    print("Your data folder was not touched.")


def cmd_install_launchd(a):
    if sys.platform != "darwin":
        raise SystemExit("install-launchd is for macOS.")
    exe = shutil.which("mailindex") or str(Path(sys.argv[0]).resolve())
    agents = Path.home() / "Library" / "LaunchAgents"
    agents.mkdir(parents=True, exist_ok=True)
    logs = data_dir() / "logs"
    logs.mkdir(exist_ok=True)
    jobs = {
        "run": {"ProgramArguments": [exe, "run"], "StartInterval": a.interval_minutes * 60, "RunAtLoad": True},
        "web": {"ProgramArguments": [exe, "serve"], "KeepAlive": True, "RunAtLoad": True},
        "brief": {
            "ProgramArguments": [exe, "brief", "--notify"],
            "StartCalendarInterval": [{"Weekday": d, "Hour": 7, "Minute": 40} for d in range(1, 6)],
        },
    }
    uid = subprocess.run(["id", "-u"], capture_output=True, text=True).stdout.strip()
    env = {"MAILINDEX_HOME": os.environ["MAILINDEX_HOME"]} if os.environ.get("MAILINDEX_HOME") else {}
    for name, spec in jobs.items():
        label = LABELS[name]
        spec.update(Label=label, StandardOutPath=str(logs / f"{name}.log"), StandardErrorPath=str(logs / f"{name}.err"))
        if env:
            spec["EnvironmentVariables"] = env
        path = agents / f"{label}.plist"
        with path.open("wb") as fh:
            plistlib.dump(spec, fh)
        print(f"Wrote {path}")
        if a.load:
            subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(path)], capture_output=True)
            for attempt in range(5):  # bootout completes asynchronously; bootstrap can briefly fail
                done = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(path)], capture_output=True)
                if done.returncode == 0:
                    break
                time.sleep(1 + attempt)
            else:
                raise SystemExit(f"Could not load {label}: {done.stderr.decode().strip()}")
            print(f"Loaded {label}")
    if not a.load:
        print("Run again with --load to start them.")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        prog="mailindex", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create the data folder and config").set_defaults(fn=cmd_init)
    sub.add_parser("login", help="sign in to Microsoft 365 (device code)").set_defaults(fn=cmd_login)
    dr = sub.add_parser("doctor", help="check the whole setup and say how to fix problems")
    dr.add_argument("--offline", action="store_true", help="skip the Microsoft 365 check")
    dr.set_defaults(fn=cmd_doctor)
    sub.add_parser("backup", help="write a database backup now").set_defaults(fn=cmd_backup)
    sub.add_parser("uninstall-launchd", help="remove the scheduled jobs (keeps your data)").set_defaults(
        fn=cmd_uninstall_launchd
    )
    sub.add_parser("sync", help="ingest mail, calendar and attachments (no model calls)").set_defaults(fn=cmd_sync)
    an = sub.add_parser("analyse", help="analyse queued mail now, at standard prices")
    an.add_argument("--limit", type=int, default=None, help="maximum requests (conversation chunks)")
    an.add_argument("--dry-run", action="store_true")
    an.add_argument("--yes", action="store_true")
    an.add_argument("--confirm-over", type=float, default=5.0)
    an.set_defaults(fn=cmd_analyse)
    bf = sub.add_parser("backfill", help="analyse the whole backlog via the Batches API (half price)")
    bf.add_argument("--dry-run", action="store_true")
    bf.add_argument("--yes", action="store_true")
    bf.set_defaults(fn=cmd_backfill)
    sub.add_parser("collect", help="collect finished batch results").set_defaults(fn=cmd_collect)
    r = sub.add_parser("run", help="scheduled job: ingest, collect, analyse new mail, plan")
    r.add_argument("--limit", type=int, default=None)
    r.set_defaults(fn=cmd_run)
    b = sub.add_parser("brief", help="print the daily intelligence brief")
    b.add_argument("--notify", action="store_true", help="also show a macOS notification")
    b.set_defaults(fn=cmd_brief)
    sub.add_parser("serve", help="run the dashboard").set_defaults(fn=cmd_serve)
    sub.add_parser("open", help="open the dashboard in your browser").set_defaults(fn=cmd_open)
    sub.add_parser("status", help="counts, spend and recent runs").set_defaults(fn=cmd_status)
    li = sub.add_parser("install-launchd", help="schedule runs, the brief and the dashboard (macOS)")
    li.add_argument("--interval-minutes", type=int, default=30)
    li.add_argument("--load", action="store_true")
    li.set_defaults(fn=cmd_install_launchd)
    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
