"""``main.py`` — the control center — wires the configuration files and the Scan together.

These tests cover only the wiring: ``init_monitor_db`` must reach the init
script, pass the path through, and return the initialized path. The script's
own behaviour (creation, idempotency, loud failure) is covered by
``test_database.py``.

``write_config`` is wiring too: it must read the store's URL from the
working directory's ``config/db.json`` and reach the config module on
it, returning its counts. The module's own behaviour (what lands in the
store, idempotency, bringing Jobs in line) is covered by
``test_config.py``.
"""

import json
from pathlib import Path

from gis_driftmonitor import main
from gis_driftmonitor.database import monitor_db

JOBS = [
    {
        "key": "datasync",
        "name": "Datasync",
        "server": "SERVER-A",
        "description": "Synchronizes FOT features into GIS layers.",
        "owner": None,
        "active": True,
        "max_interval_h": 24.0,
        "grace_h": 6.0,
        "anomaly_k": 3.0,
        "parser": "datasync",
    },
    {
        "key": "partshoering",
        "name": "Partshøring",
        "server": "SERVER-A",
        "description": "Copies the party views into the party extract tables.",
        "owner": None,
        "active": True,
        "max_interval_h": 24.0,
        "grace_h": 6.0,
        "anomaly_k": 3.0,
        "parser": "partshoering",
    },
]

SOURCES = [
    {
        "job_key": "datasync",
        "kind": "file",
        "location": r"\\SERVER-A\logs\datasync\DataSync*.txt",
        "connection_url": None,
    },
    {
        "job_key": "datasync",
        "kind": "file",
        "location": r"\\SERVER-A\logs\datasync\DataSync*.csv",
        "connection_url": None,
    },
    {
        "job_key": "partshoering",
        "kind": "file",
        "location": r"\\SERVER-A\scripts\partshoering\Logs\log_partshoering_[0-9]*.log",
        "connection_url": None,
    },
]


def test_init_monitor_db_initializes_the_store(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    db_path = main.init_monitor_db()

    assert db_path == Path(monitor_db.DB_NAME)
    # A real SQLite file was created, not a 0-byte stub.
    assert db_path.stat().st_size > 0


def test_init_monitor_db_passes_the_path_through(tmp_path):
    db_path = tmp_path / "elsewhere" / monitor_db.DB_NAME

    initialized = main.init_monitor_db(db_path)

    assert initialized == db_path
    assert db_path.exists()


def test_write_config_writes_the_store(tmp_path, monkeypatch):
    # The control center reads its store URL from the working
    # directory's config/db.json and its Jobs from config/jobs.json
    # (decision 0009); the configuration files resolve the production
    # Evidence from their own facts, so the working directory holds
    # nothing but the store.
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "db.json").write_text(
        json.dumps({"monitor_db_url": f"sqlite:///{(tmp_path / 'monitor.db').as_posix()}"}),
        encoding="utf-8",
    )
    (tmp_path / "config" / "jobs.json").write_text(
        json.dumps({"jobs": JOBS, "evidence_sources": SOURCES}, ensure_ascii=False),
        encoding="utf-8",
    )

    added = main.write_config()

    assert (added.jobs, added.evidence_sources) == (2, 3)

    # Re-running the control center's config step is safe: the write
    # is idempotent, so a re-run only re-aligns the store.
    assert main.write_config() == (0, 0)
