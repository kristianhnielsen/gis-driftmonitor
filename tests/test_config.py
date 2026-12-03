"""``config.py`` — the monitor's production configuration (decision 0009).

``config/jobs.json`` is the "rows entered by hand": ``write_config``
brings the store in line with it — Jobs updated to the file's facts,
missing Jobs and Evidence sources inserted — and writes nothing else:
no Metric Rules (judge after scanning), no retention policies (deleting
Evidence is the store's call, decision 0006). The file is not version
controlled, so these tests write their own.
"""

import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine

from gis_driftmonitor.config import write_config
from gis_driftmonitor.database import monitor_tables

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
        "location": r"\\SERVER-B\scripts\partshoering\Logs\log_partshoering_[0-9]*.log",
        "connection_url": None,
    },
]


@pytest.fixture()
def engine(tmp_path: Path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'monitor.db').as_posix()}")
    yield engine
    engine.dispose()


def _all(engine: Engine, table) -> list:
    with engine.connect() as conn:
        return conn.execute(select(table)).all()


def jobs_file(tmp_path: Path, jobs=JOBS, sources=SOURCES) -> Path:
    """A jobs file in the temporary directory, with overrides applied."""
    path = tmp_path / "jobs.json"
    path.write_text(
        json.dumps({"jobs": jobs, "evidence_sources": sources}, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def test_write_config_registers_the_jobs_and_their_sources(engine, tmp_path):
    added = write_config(engine, jobs_file(tmp_path))
    tables = monitor_tables.tables()

    assert (added.jobs, added.evidence_sources) == (2, 3)
    jobs = _all(engine, tables.job)
    assert {job.key for job in jobs} == {"datasync", "partshoering"}
    assert all(job.active and job.parser in ("datasync", "partshoering") for job in jobs)

    # The locations are the file's own facts: the store holds them as
    # written, whether the shares are reachable from this machine or not
    # — the Scan finds the folders from any working directory, and an
    # unreadable one is a reported skip, never a silent one.
    sources = _all(engine, tables.evidence_source)
    assert all(source.kind == "file" and source.connection_url is None for source in sources)
    assert {source.location for source in sources} == {
        source["location"] for source in SOURCES
    }

    # Nothing else is written: no Rules to judge with before
    # the history is scanned, no retention policies — the store's
    # default posture keeps Evidence forever (decision 0006).
    assert not _all(engine, tables.metric_definition)
    assert not _all(engine, tables.evidence_retention)


def test_write_config_re_run_inserts_nothing(engine, tmp_path):
    config = jobs_file(tmp_path)
    write_config(engine, config)

    assert write_config(engine, config) == (0, 0)
    tables = monitor_tables.tables()
    assert len(_all(engine, tables.job)) == 2
    assert len(_all(engine, tables.evidence_source)) == 3


def test_a_job_is_brought_in_line_not_duplicated(engine, tmp_path):
    """The file is the source of truth for a Job's facts (decision 0009): a
    settled TODO — here the datasync Job's Server and schedule —
    updates the existing row, and adds nothing."""
    write_config(engine, jobs_file(tmp_path))
    edited = [dict(job) for job in JOBS]
    edited[0].update(server="SERVER-B", max_interval_h=12.0)

    added = write_config(engine, jobs_file(tmp_path, jobs=edited))

    assert added == (0, 0)
    tables = monitor_tables.tables()
    (datasync,) = [
        job for job in _all(engine, tables.job) if job.key == "datasync"
    ]
    assert (datasync.server, datasync.max_interval_h) == ("SERVER-B", 12.0)
    assert len(_all(engine, tables.job)) == 2


def test_a_changed_location_is_a_new_source(engine, tmp_path):
    """Sources are insert-only: a settled real Evidence
    location lands as a new row; the old one stays until deleted by
    hand — the store is never quietly re-pointed."""
    write_config(engine, jobs_file(tmp_path))
    moved = [dict(source) for source in SOURCES]
    moved[0]["location"] = r"\\SERVER-B\evidence\DataSync*.txt"

    added = write_config(engine, jobs_file(tmp_path, sources=moved))

    assert added.evidence_sources == 1
    tables = monitor_tables.tables()
    locations = {
        source.location for source in _all(engine, tables.evidence_source)
    }
    assert r"\\SERVER-B\evidence\DataSync*.txt" in locations
    assert r"\\SERVER-A\logs\datasync\DataSync*.txt" in locations
    assert len(locations) == 4


def test_a_missing_config_file_fails_loudly(engine, tmp_path):
    with pytest.raises(RuntimeError, match="Copy config/jobs.example.json"):
        write_config(engine, tmp_path / "jobs.json")


def test_a_config_file_with_no_jobs_fails_loudly(engine, tmp_path):
    empty = jobs_file(tmp_path, jobs=[], sources=[])
    with pytest.raises(RuntimeError, match="No jobs stated"):
        write_config(engine, empty)
