"""GIS Drift Monitor — the control center.

The place the monitor's work is started from by hand. Its functions
initialize the monitor's single store — ``init_monitor_db`` for
``monitor.db``, which holds both what the monitor is told (Jobs, Evidence
sources, Rules) and what it found (Run envelopes, Processes, Metric
values, findings; decision 0004) — configure it for production
(``write_config``, the gitignored ``config/jobs.json``, decision 0009) and run
the real harvesting pass (``run_scan``, the Scan — scan.py, decision 0007).
The seed is development scaffolding and no longer part of the flow:
nothing synthetic reaches the store.

Run it directly with::

    uv run python -m gis_driftmonitor.main
"""

from pathlib import Path

from sqlalchemy import create_engine

from gis_driftmonitor import config, scan
from gis_driftmonitor.database import monitor_db
from gis_driftmonitor.settings import monitor_db_url


def init_monitor_db(db_path: Path = Path(monitor_db.DB_NAME)) -> Path:
    """Initialize the monitor database: create monitor.db if it is missing.

    An existing database is never altered; a file that is not a SQLite
    database fails loudly. See ``monitor_db.init`` for the full contract.

    Returns the initialized database's path.
    """
    return monitor_db.init(db_path)


def write_config() -> config.ConfigCount:
    """Bring the store's configuration in line with the jobs file.

    The gitignored ``config/jobs.json`` is the production "rows entered by
    hand" (decision 0009): the Jobs to watch and where their Evidence lives.
    The store's connection URL is read from the working directory's
    ``config/db.json`` (decision 0004). Idempotent — safe after every edit of
    the file.

    Returns the counts of what was added.
    """
    engine = create_engine(monitor_db_url())
    try:
        return config.write_config(engine)
    finally:
        engine.dispose()


def run_scan(dry_run: bool = False) -> scan.ScanCount:
    """Run one Scan pass: the monitor's real harvesting pass, against the store.

    The Scan (scan.py, decision 0007) reads the store's own configuration —
    every active Job's file Evidence sources, its Rules, its retention
    policies — and records the Runs and Processes the Evidence
    documents, their Anomalies and Missed findings. The store's
    connection URL is read from the working directory's
    ``config/db.json`` (decision 0004). ``dry_run`` reports what the pass would record without
    writing anything.

    Returns the pass's counts.
    """
    engine = create_engine(monitor_db_url())
    try:
        return scan.run_scan(engine, dry_run=dry_run)
    finally:
        engine.dispose()


if __name__ == "__main__":
    print("Starting GIS Drift Monitor...")
    config_added = write_config()
    print(
        f"config added: {config_added.jobs} jobs,"
        f" {config_added.evidence_sources} evidence sources"
    )
    result = run_scan()
    print(
        f"scan: {result.runs} runs,"
        f" {result.processes} processes,"
        f" {result.metric_values} metric values"
    )
    print(
        f"findings: {result.anomalies} anomalies,"
        f" {result.missed} missed, {result.missed_resolved} missed resolved"
    )
    for note in result.skipped:
        print(f"skipped: {note}")
    for path in result.evidence_deleted:
        print(f"evidence deleted: {path}")
