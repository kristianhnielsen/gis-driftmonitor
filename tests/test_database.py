"""The init script creates the monitor database as a valid, empty SQLite file.

``monitor_db.py`` is the initialization seam for the monitor's single store
(decision 0004): it creates ``monitor.db`` if it is missing, never alters an
existing one, and fails loudly on a file that is not a database. The store's
tables land with the feature work that needs them; these tests grow with
them.
"""

import re
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from gis_driftmonitor.database import monitor_db, monitor_tables

DB = monitor_db.DB_NAME


def rows(db_path: Path, sql: str) -> list[tuple]:
    """Every row of ``sql`` run against the database."""
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def tables_in(db_path: Path) -> list[tuple]:
    return rows(db_path, "SELECT name FROM sqlite_master WHERE type = 'table'")


def table_info(db_path: Path, table: str) -> dict[str, tuple]:
    """The table's columns, by name: (type, notnull)."""
    return {
        row[1]: (row[2], row[3])
        for row in rows(db_path, f"PRAGMA table_info({table})")
    }


def foreign_keys(db_path: Path, table: str) -> list[tuple[str, str, str]]:
    """The table's foreign keys, as (from_column, to_table, to_column)."""
    return [
        (row[3], row[2], row[4])
        for row in rows(db_path, f"PRAGMA foreign_key_list({table})")
    ]


def test_init_creates_an_empty_database(tmp_path):
    db_path = monitor_db.init(tmp_path / DB)

    assert db_path == tmp_path / DB
    # A real SQLite file, not the 0-byte stub a bare connect() leaves.
    assert db_path.stat().st_size > 0
    # The store's tables land with the feature work that needs them.
    assert tables_in(db_path) == []


def test_init_creates_missing_parent_directories(tmp_path):
    db_path = tmp_path / "stores" / DB

    monitor_db.init(db_path)

    assert tables_in(db_path) == []


def test_init_never_alters_an_existing_database(tmp_path):
    db_path = tmp_path / DB
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE keep_me (id INTEGER PRIMARY KEY)")
        conn.commit()
    finally:
        conn.close()

    monitor_db.init(db_path)

    assert tables_in(db_path) == [("keep_me",)]


def test_init_fails_loudly_on_a_file_that_is_not_a_database(tmp_path):
    db_path = tmp_path / DB
    db_path.write_text("not a database")

    with pytest.raises(RuntimeError, match=re.escape(str(db_path))):
        monitor_db.init(db_path)

    # A file that cannot be opened is never overwritten either.
    assert db_path.read_text() == "not a database"


def test_init_defaults_to_the_scripts_own_database(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    db_path = monitor_db.init()

    assert db_path == Path(DB)
    assert tables_in(db_path) == []


def test_ensure_creates_the_monitors_tables(tmp_path):
    db_path = tmp_path / DB
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        monitor_tables.ensure(engine)
    finally:
        engine.dispose()

    assert {name for (name,) in tables_in(db_path)} == {
        "job",
        "evidence_source",
        "evidence_retention",
        "metric_definition",
        "run",
        "process",
        "metric_value",
        "finding",
    }
    # One database, so the Run references its Job by a real foreign key
    # (decision 0004) — and the Process and Metric values reference the Run
    # envelope and Process as before.
    assert foreign_keys(db_path, "run") == [("job_key", "job", "key")]
    assert foreign_keys(db_path, "process") == [("run_id", "run", "id")]
    assert foreign_keys(db_path, "metric_value") == [("process_id", "process", "id")]
    # The retention policy references its source the same way (decision 0006).
    assert foreign_keys(db_path, "evidence_retention") == [
        ("evidence_source_id", "evidence_source", "id")
    ]


def test_evidence_retention_defaults_to_keeping_the_files(tmp_path):
    db_path = tmp_path / DB
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        monitor_tables.ensure(engine)
    finally:
        engine.dispose()

    # The policy is its own table (decision 0006): delete_after_parse off by
    # default, like a Job's active flag, and a window of 0 days — which
    # together say the source's files may go right after their facts are
    # recorded, the behaviour the old boolean had. Not null, so a policy
    # always says one thing or the other.
    info = table_info(db_path, "evidence_retention")
    assert info["delete_after_parse"] == ("BOOLEAN", 1)
    assert info["keep_days"] == ("INTEGER", 1)
    # A raw INSERT that says nothing gets the defaults too — the
    # server-side defaults cover DB Browser-style inserts.
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO evidence_source (job_key, kind, location)"
            " VALUES ('datasync', 'file', 'C:\\evidence\\DataSync*.txt')"
        )
        conn.execute(
            "INSERT INTO evidence_retention (evidence_source_id)"
            " SELECT id FROM evidence_source"
        )
        (flag, keep_days) = conn.execute(
            "SELECT delete_after_parse, keep_days FROM evidence_retention"
        ).fetchone()
        conn.commit()
        # A window can only ever be a non-negative number of days.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO evidence_source (job_key, kind, location)"
                " VALUES ('datasync', 'query', 'SELECT 1')"
            )
            conn.execute(
                "INSERT INTO evidence_retention"
                " (evidence_source_id, delete_after_parse, keep_days)"
                " SELECT id, 1, -7 FROM evidence_source WHERE kind = 'query'"
            )
            conn.commit()
    finally:
        conn.close()
    assert not flag
    assert keep_days == 0
    # A source without a policy row keeps its Evidence forever: the
    # policy's absence is the store's default-off posture.
    conn = sqlite3.connect(db_path)
    try:
        (rows,) = conn.execute("SELECT COUNT(*) FROM evidence_retention").fetchone()
    finally:
        conn.close()
    assert rows == 1


def test_metric_values_and_limits_are_integers(tmp_path):
    db_path = tmp_path / DB
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        monitor_tables.ensure(engine)
    finally:
        engine.dispose()

    # Metric values are integers (GLOSSARY.md): counts, 0/1 flags, durations
    # in whole minutes.
    assert table_info(db_path, "metric_value")["value"] == ("INTEGER", 1)
    # A Metric definition's limits are integers too, so a limit can always
    # meet a value.
    info = table_info(db_path, "metric_definition")
    assert info["min_value"] == ("INTEGER", 0)
    assert info["max_value"] == ("INTEGER", 0)


def test_metric_definitions_scope_to_a_layer_pair_or_the_whole_job(tmp_path):
    db_path = tmp_path / DB
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        monitor_tables.ensure(engine)
    finally:
        engine.dispose()

    # A Process records the layer pair it worked on: the Source synced
    # into the Output layer (GLOSSARY.md).
    process_info = table_info(db_path, "process")
    assert process_info["output_layer"] == ("VARCHAR(200)", 1)
    assert process_info["source"] == ("VARCHAR(200)", 1)
    # A Metric definition targets the same pair — or, with both NULL, the
    # Job-wide default for the Metric that a layer-pair rule overrides.
    definition_info = table_info(db_path, "metric_definition")
    assert definition_info["output_layer"] == ("VARCHAR(200)", 0)
    assert definition_info["source"] == ("VARCHAR(200)", 0)
