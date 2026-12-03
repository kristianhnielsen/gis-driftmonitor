"""The monitor's production configuration: the Jobs to watch, where their
Evidence lives — loaded from ``config/jobs.json`` (decision 0009).

This module loads the "rows entered by hand": the reviewed place a
human states what the monitor should watch. ``config/jobs.json`` is not
version controlled — server names, share paths and connection URLs
belong to the deployment, not the source — so every installation starts
from the tracked ``config/jobs.example.json``. ``write_config`` brings
the store in line with the file: a Job already present is updated to the
file's facts (the file is their source of truth), a missing Job or
Evidence source is inserted. The store keeps its single-copy role (decision
0004); one call, idempotent, is enough after every edit.

An Evidence location states a fact, reachability included: a share that
is not readable from the machine the Scan runs on is the environment's
concern — a Scan that cannot read a Job's Evidence folder reports the
skip and keeps going, so the file states the location and the
environment decides the rest. When a location is settled, edit it in
``config/jobs.json`` and re-run: the new location lands as a new source
row, and the old row is deleted by hand (one DELETE, reviewed by the
same eyes that edited the file).

No Metric Rules are written: a Rule is a judgement, and judging
production before its history is scanned would only re-create the seed's
demonstrative noise. Enter Rules by hand once the scanned history shows
what each layer pair really moves. No retention policy is written
either: deletion is the store's call (decision 0006), so production Evidence
is kept until a policy is entered deliberately.

Run it through the control center with::

    uv run python -m gis_driftmonitor.main
"""

import json
from pathlib import Path
from typing import NamedTuple

from sqlalchemy import and_, insert, select, update
from sqlalchemy.engine import Engine

from gis_driftmonitor.database import monitor_tables

DEFAULT_CONFIG = Path("config/jobs.json")


class Config(NamedTuple):
    """A jobs file's facts: the Jobs to watch and where their Evidence lives."""

    jobs: list[dict]
    evidence_sources: list[dict]


class ConfigCount(NamedTuple):
    """The config rows ``write_config`` added — Jobs and Evidence sources.

    Updates to Jobs already present are not additions: a re-run that only
    aligned the store with the file reports zero."""

    jobs: int
    evidence_sources: int


def load_config(config_path: Path | str = DEFAULT_CONFIG) -> Config:
    """The Jobs and Evidence sources a jobs file (``config/jobs.json`` by
    default) states.

    Raises RuntimeError when the file is missing — copy
    ``config/jobs.example.json`` — or when it states no Jobs: a monitor
    with nothing to watch is a configuration mistake, not a quiet pass.
    """
    path = Path(config_path)
    if not path.exists():
        raise RuntimeError(
            f"Missing jobs config {path}. Copy config/jobs.example.json"
            " to config/jobs.json and state the Jobs to watch (decision 0009)."
        )
    document = json.loads(path.read_text(encoding="utf-8"))
    jobs = document.get("jobs", [])
    if not jobs:
        raise RuntimeError(f"No jobs stated in {path}: nothing to watch.")
    return Config(jobs=jobs, evidence_sources=document.get("evidence_sources", []))


def write_config(
    engine: Engine, config_path: Path | str = DEFAULT_CONFIG
) -> ConfigCount:
    """Bring the store's configuration in line with a jobs file (decision 0009).

    Creates the store's tables first if they are missing (the same
    development convenience as everywhere else; normally the store is
    hand-created). Every Job the file states is brought in line:
    inserted when its key is absent, updated to the file's facts when
    present — the file is the source of truth for a Job's facts. Every
    source it states is inserted when its (job, kind, location) is
    absent; an existing source is never altered or moved.

    Metric Rules and retention policies are deliberately not written
    (the seed's noise, decision 0006): judge after scanning, delete after
    deciding.

    Returns the counts of what was added.
    """
    config = load_config(config_path)
    monitor_tables.ensure(engine)
    tables = monitor_tables.tables(monitor_tables.schema_for(engine))

    jobs_added = sources_added = 0
    with engine.begin() as conn:
        for job in config.jobs:
            found = tables.job.c.key == job["key"]
            exists = conn.execute(select(tables.job).where(found)).first()
            if exists is None:
                conn.execute(insert(tables.job).values(**job))
                jobs_added += 1
            else:
                conn.execute(update(tables.job).where(found).values(**job))
        for source in config.evidence_sources:
            found = and_(
                tables.evidence_source.c.job_key == source["job_key"],
                tables.evidence_source.c.kind == source["kind"],
                tables.evidence_source.c.location == source["location"],
            )
            if conn.execute(select(tables.evidence_source).where(found)).first() is None:
                conn.execute(insert(tables.evidence_source).values(**source))
                sources_added += 1
    return ConfigCount(jobs_added, sources_added)
