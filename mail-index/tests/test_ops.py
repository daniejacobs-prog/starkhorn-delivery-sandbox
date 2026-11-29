import sqlite3
from datetime import date, timedelta

import pytest

from mailindex import cli, db, ops
from mailindex.config import data_dir


def test_backup_is_consistent_private_and_rotated(conn):
    conn.execute("INSERT INTO runs(kind, started_at, finished_at, detail) VALUES ('run', 'a', 'b', 'c')")
    conn.commit()
    path = ops.backup(conn)
    assert path and path.exists() and (path.stat().st_mode & 0o077) == 0
    assert sqlite3.connect(path).execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    assert ops.backup(conn) is None  # once a day unless forced
    folder = path.parent
    for i in range(1, 10):
        (folder / f"mailindex-{(date.today() - timedelta(days=i)).isoformat()}.db").write_bytes(b"x")
    ops.backup(conn, force=True)
    assert len(list(folder.glob("mailindex-*.db"))) == ops.BACKUPS_KEPT


def test_schema_version_and_refuses_newer(conn):
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    conn.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
    with pytest.raises(SystemExit):
        db.migrate(conn)


def test_logging_writes_rotating_file():
    log = ops.setup_logging()
    log.info("hello from the test")
    for h in log.handlers:
        h.flush()
    assert "hello from the test" in (data_dir() / "logs" / "mailindex.log").read_text()
    for h in list(log.handlers):  # leave no handlers behind for other tests
        log.removeHandler(h)
        h.close()


def test_doctor_reports_fixes(cfg, conn):
    cfg.tenant_id = ""
    report = ops.doctor(cfg, conn, client=None, online=False)
    text = report.report()
    assert not report.ok
    assert "FAIL Tenant and client IDs set" in text and "register-entra-app.sh" in text
    assert "OK   Database integrity" in text and "OK   Full-text search (FTS5) available" in text


def test_doctor_checks_folders_online(cfg, conn):
    class G:
        def list_folders(self):
            return [{"displayName": "CA"}, {"displayName": "Inbox"}]

    text = ops.doctor(cfg, conn, client=G(), online=True).report()
    assert "OK   Priority folder 'CA' exists" in text
    assert "FAIL Priority folder 'CA Sent' exists" in text


def test_cli_doctor_runs_without_config(capsys):
    with pytest.raises(SystemExit):
        cli.main(["doctor", "--offline"])
    assert "FAIL Configuration found" in capsys.readouterr().out


def test_cli_init_then_doctor(capsys):
    cli.main(["init"])
    with pytest.raises(SystemExit):  # the example config still has placeholders
        cli.main(["doctor", "--offline"])
    out = capsys.readouterr().out
    assert "OK   Configuration found" in out and "FAIL Your addresses configured" in out
