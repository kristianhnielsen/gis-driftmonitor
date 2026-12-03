"""Seed the dev store: mock config, and the Runs and Processes from the
collected Evidence.

Development scaffolding, not part of the monitor itself (the Scan that
will read Evidence is): ``seed_config`` gives the store its first
configuration — the two sample Jobs ``datasync`` and ``partshoering``
with placeholder values (their human facts are still TODO in their
NOTE.md files) and two invented Jobs that exercise the store's shape,
every file source landing its retention policy alongside it (decision 0006)
— and ``seed_runs`` records the Run envelopes and Processes the Evidence
in ``samples/`` documents: each Job's synthetic samples
(evidence/datasync.py, evidence/partshoering.py).

Like every fact about a deployment, the seed's configuration lives in a
JSON file, not the source (decision 0009): ``config/seed.json``, copied
from the tracked ``config/seed.example.json`` — a minimal generic example
of the schema. The demo configuration whose Evidence folders point at
the repository's own synthetic samples — so the public test suite works
out of the box — lives with the tests (``tests/fixtures/seed.demo.json``).
A private deployment points its own ``config/seed.json`` wherever its
Evidence lives.

Seeding is idempotent: every row is checked against its natural key
before insert (Job by key, Evidence source by job, kind and location,
Metric definition by job and name, Run by job and dedupe identity), so
re-running against a seeded store inserts nothing and reports zero. The
seed never wipes or alters; to start over, delete the dev database file
and re-run.

Evidence is only ever read — with one exception, and it is the store's
call, not the seed's: a file Evidence source whose retention policy
(``evidence_retention``, decision 0006) flags ``delete_after_parse`` has its
files deleted once their facts are committed and their Run has aged past
the policy's ``keep_days`` window (below).

The control center no longer seeds (decision 0009): it configures from
``config/jobs.json`` and scans. This module remains the development
scaffolding — the tests and the lessons use it — and its equivalent
one-shot entry is ``seed.seed_config`` plus ``seed.seed_runs`` against
an engine of the caller's choosing.
"""

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatch
from pathlib import Path
from typing import NamedTuple

from sqlalchemy import and_, insert, select
from sqlalchemy.engine import Engine

from gis_driftmonitor.database import monitor_tables
from gis_driftmonitor.evidence import datasync, partshoering

# The seed's configuration file, read from the working directory like
# the store's own path (monitor_db.py) — run the seed from the
# repository root. The tracked config/seed.example.json is the schema's
# minimal generic documentation, the tests' demo configuration is
# tests/fixtures/seed.demo.json, and the deployment's own
# config/seed.json is never versioned (decision 0009).
DEFAULT_SEED = Path("config/seed.json")


class SeedData(NamedTuple):
    """A seed file's facts: the Jobs to seed, and where their Evidence lives.

    ``evidence_dirs`` maps a Job's key to the folders its file sources
    are built from — one source per glob in ``evidence_globs`` per
    folder, each landing the placeholder retention window
    (``sample_keep_days``). ``evidence_sources`` holds the sources
    stated in full — the invented Jobs' file and query sources — their
    ``keep_days`` riding along. ``metric_definitions`` are the seed's
    demonstrative Rules, each already carrying its ``job_key``.
    """

    jobs: list[dict]
    evidence_sources: list[dict]
    evidence_dirs: dict[str, tuple[Path, ...]]
    evidence_globs: dict[str, tuple[str, ...]]
    sample_keep_days: int | None
    metric_definitions: list[dict]


def load_seed(seed_path: Path | str = DEFAULT_SEED) -> SeedData:
    """The seed's facts, from ``config/seed.json`` (default) or the given
    file.

    Raises RuntimeError when the file is missing: copy
    ``config/seed.example.json`` to ``config/seed.json`` and edit it
    (decision 0009).
    """
    path = Path(seed_path)
    if not path.exists():
        raise RuntimeError(
            f"Missing seed config {path}. Copy config/seed.example.json"
            " to config/seed.json and state the dev store's Jobs (decision 0009)."
        )
    document = json.loads(path.read_text(encoding="utf-8"))
    return SeedData(
        jobs=document.get("jobs", []),
        evidence_sources=document.get("evidence_sources", []),
        evidence_dirs={
            job_key: tuple(Path(folder) for folder in folders)
            for job_key, folders in document.get("evidence_dirs", {}).items()
        },
        evidence_globs={
            job_key: tuple(patterns)
            for job_key, patterns in document.get("evidence_globs", {}).items()
        },
        sample_keep_days=document.get("sample_keep_days"),
        metric_definitions=document.get("metric_definitions", []),
    )


class ConfigSeedCount(NamedTuple):
    """Rows the config seed inserted, by table."""

    jobs: int
    evidence_sources: int
    evidence_retentions: int
    metric_definitions: int


class RunsSeedCount(NamedTuple):
    """Rows the runs seed inserted, by table — and the Evidence it deleted."""

    runs: int
    processes: int
    metric_values: int
    # The Evidence files deleted after their facts were committed: only
    # files of sources whose retention policy flags delete_after_parse,
    # and only ones whose newest Run has aged past the source's keep_days
    # window (decision 0006). Empty unless a source is flagged; the flag
    # defaults to off.
    evidence_deleted: tuple[Path, ...] = ()


# Each Job's Evidence harvest: reading one of the Job's Evidence folders
# into its Run facts, each with the files that document it. The parsers
# stay one module per Job and only ever read (evidence/__init__.py);
# these are the only wiring the seed needs.
_HARVESTERS = {
    "datasync": datasync.runs,
    "partshoering": partshoering.runs,
}


def _evidence_dirs(
    defaults: Mapping[str, tuple[Path, ...]],
    overrides: Mapping[str, Path | str | Sequence[Path | str]] | None,
) -> dict[str, tuple[Path, ...]]:
    """Each Job's Evidence folders, the seed file's defaults or the override.

    A Job's override replaces its folders entirely — a single folder is
    the common case, a sequence harvests them in order.
    """
    dirs = {job_key: tuple(folders) for job_key, folders in defaults.items()}
    for job_key, folders in (overrides or {}).items():
        dirs[job_key] = (
            (folders,) if isinstance(folders, (str, Path)) else tuple(folders)
        )
    return {
        job_key: tuple(Path(folder) for folder in folders)
        for job_key, folders in dirs.items()
    }


def seed_config(
    engine: Engine,
    evidence_dirs: Mapping[str, Path | str | Sequence[Path | str]] | None = None,
    seed_path: Path | str = DEFAULT_SEED,
) -> ConfigSeedCount:
    """Seed the store with the seed file's Jobs and Evidence sources.

    Creates the store's tables first if they are missing (development
    convenience; normally the store is hand-created). Idempotent: a Job
    already present (by key), an Evidence source already present (by job,
    kind and location), a retention policy already present (by source)
    or a Metric definition already present (by job, layer pair and name)
    is skipped, never duplicated or altered.

    ``evidence_dirs`` maps a Job's key to its Evidence folder or folders,
    overriding that Job's defaults in the seed file's ``evidence_dirs``;
    the other Jobs keep theirs. Every file source — one glob of the
    Job's ``evidence_globs`` per folder — is stored as a resolved
    absolute glob, so the future Scan finds the sources regardless of
    the working directory it runs from. Each file source also lands its
    ``evidence_retention`` policy (decision 0006) — a window without the
    switch: ``delete_after_parse`` stays off, because deletion is the
    store's call and the seed never switches it on, so a dev seed never
    deletes anything. The sample Jobs' sources carry the placeholder
    decade window (``sample_keep_days``; the real windows are TODO in
    the Jobs' NOTE.md files, like their other placeholder facts) and the
    invented fot-export Job's the week it demonstrates. A source seeded
    without a window (the query source, the retired Job's) carries no
    policy row at all.
    """
    seed = load_seed(seed_path)
    monitor_tables.ensure(engine)
    tables = monitor_tables.tables(monitor_tables.schema_for(engine))
    dirs = _evidence_dirs(seed.evidence_dirs, evidence_dirs)

    # One file source per Evidence folder, in the Job's folder order.
    sources = []
    for job_key, patterns in seed.evidence_globs.items():
        if seed.sample_keep_days is None:
            raise RuntimeError(
                "The seed file states no sample_keep_days: the folder"
                " sources cannot land their placeholder retention window."
            )
        for folder in dirs.get(job_key, ()):
            resolved = folder.resolve()
            sources.extend(
                {
                    "job_key": job_key,
                    "kind": "file",
                    "location": str(resolved / pattern),
                    "connection_url": None,
                    # The placeholder retention window (decision 0006), riding
                    # along until the source is inserted and becoming its
                    # evidence_retention row.
                    "keep_days": seed.sample_keep_days,
                }
                for pattern in patterns
            )
    sources.extend(seed.evidence_sources)
    jobs = seed.jobs
    metrics = seed.metric_definitions

    jobs_added = sources_added = retentions_added = metrics_added = 0
    with engine.begin() as conn:
        for job in jobs:
            if _exists(conn, tables.job, tables.job.c.key == job["key"]):
                continue
            conn.execute(insert(tables.job).values(**job))
            jobs_added += 1
        for source in sources:
            found = and_(
                tables.evidence_source.c.job_key == source["job_key"],
                tables.evidence_source.c.kind == source["kind"],
                tables.evidence_source.c.location == source["location"],
            )
            # A file source's retention window rides along in its dict;
            # it belongs to the evidence_retention row, not the source.
            keep_days = source.pop("keep_days", None)
            source_id = conn.execute(
                select(tables.evidence_source.c.id).where(found)
            ).scalar()
            if source_id is None:
                result = conn.execute(insert(tables.evidence_source).values(**source))
                source_id = result.inserted_primary_key[0]
                sources_added += 1
            if keep_days is None:
                continue  # no window: no policy row, Evidence kept forever
            policy = tables.evidence_retention.c.evidence_source_id == source_id
            if _exists(conn, tables.evidence_retention, policy):
                continue
            # The window lands, the switch does not: delete_after_parse
            # stays off, so nothing a dev seed reads is ever deleted —
            # the flag is the store's to flip (decision 0006).
            conn.execute(
                insert(tables.evidence_retention).values(
                    evidence_source_id=source_id,
                    delete_after_parse=False,
                    keep_days=keep_days,
                )
            )
            retentions_added += 1
        for metric in metrics:
            found = and_(
                tables.metric_definition.c.job_key == metric["job_key"],
                # The natural key includes the layer pair: a Job-wide rule
                # and a rule for one of the Job's layers are different rows
                # (decision 0005). SQLite treats NULLs as distinct in the index,
                # so this existence check — not the index — is what keeps a
                # Job-wide rule from landing twice.
                tables.metric_definition.c.output_layer == metric.get("output_layer"),
                tables.metric_definition.c.source == metric.get("source"),
                tables.metric_definition.c.name == metric["name"],
            )
            if _exists(conn, tables.metric_definition, found):
                continue
            conn.execute(insert(tables.metric_definition).values(**metric))
            metrics_added += 1
    return ConfigSeedCount(
        jobs_added, sources_added, retentions_added, metrics_added
    )


def seed_runs(
    engine: Engine,
    evidence_dirs: Mapping[str, Path | str | Sequence[Path | str]] | None = None,
    now: datetime | None = None,
    seed_path: Path | str = DEFAULT_SEED,
) -> RunsSeedCount:
    """Seed the store with the Run envelopes and Processes the collected Evidence documents.

    Creates the store's tables first if they are missing. Reads each
    Job's Evidence folders — the datasync Job's session logs and the
    partshoering Job's daily logs (the parsers fail loudly on Evidence
    neither the samples nor the production logs document) — and records
    the Runs: Start and End, no status of its own (decision 0003), and its
    Processes, each with its Process Status and Metrics, all in UTC.
    Idempotent: a Run already recorded (by Job key and dedupe identity)
    and its Processes are skipped.

    Evidence is only ever read, unless its source in the store carries a
    retention policy that flags ``delete_after_parse`` (decision 0006): after
    the seed's transaction commits, a flagged source's files are deleted
    once their Run is older than the policy's ``keep_days`` — a file
    documenting several Runs goes only when its newest Run has aged out,
    and a source with no policy row keeps its Evidence forever. A seed
    that fails keeps everything: Evidence only ever goes once its facts
    are safely in the store.

    ``evidence_dirs`` overrides Jobs' Evidence folders, like in
    ``seed_config``. ``now`` is the UTC clock the keep_days windows are
    judged against; it defaults to the actual time and exists for the
    tests, where the samples' dates are decades apart.
    """
    seed = load_seed(seed_path)
    monitor_tables.ensure(engine)
    tables = monitor_tables.tables(monitor_tables.schema_for(engine))
    dirs = _evidence_dirs(seed.evidence_dirs, evidence_dirs)
    # The window is judged on the store's clock convention: the stored
    # timestamps are naive UTC (SQLite keeps them without the offset;
    # monitor_tables.py), so both the clock and each Run's start are
    # coerced to naive UTC before they meet.
    now = _naive_utc(now) if now is not None else _naive_utc(datetime.now(UTC))

    runs_added = processes_added = values_added = 0
    # Each flagged source's Evidence files this harvest read, with the
    # window they are kept for and the newest Run each still documents —
    # a file goes only once even its newest Run has aged past its
    # source's window, so a doubt about any recent Run can still be
    # checked against the raw Evidence (decision 0006). A dict because one
    # partshoering log documents several Runs.
    flagged: dict[Path, tuple[int, datetime]] = {}
    with engine.begin() as conn:
        for job_key, harvest in _HARVESTERS.items():
            policies = _flagged_policies(conn, tables, job_key)
            for folder in dirs.get(job_key, ()):
                for facts, paths in harvest(folder):
                    # Retention candidates first: whether this harvest
                    # records the Run or an earlier one already did, its
                    # facts are in the store by the time the commit lets
                    # Evidence go — each file judged by its own source's
                    # policy, kept as long as any of its Runs is still
                    # within the window (decision 0006).
                    for path in paths:
                        keep_days = _keep_days_for(path, policies)
                        if keep_days is None:
                            continue  # no flagged source owns the file
                        resolved = path.resolve()
                        started = _naive_utc(facts.started_at)
                        _, newest = flagged.get(resolved, (keep_days, started))
                        flagged[resolved] = (keep_days, max(newest, started))

                    found = and_(
                        tables.run.c.job_key == job_key,
                        tables.run.c.dedupe_id == facts.dedupe_id,
                    )
                    if _exists(conn, tables.run, found):
                        continue
                    result = conn.execute(
                        insert(tables.run).values(
                            job_key=job_key,
                            dedupe_id=facts.dedupe_id,
                            started_at=facts.started_at,
                            ended_at=facts.ended_at,
                        )
                    )
                    run_id = result.inserted_primary_key[0]
                    runs_added += 1
                    for process in facts.processes:
                        result = conn.execute(
                            insert(tables.process).values(
                                run_id=run_id,
                                output_layer=process.output_layer,
                                source=process.source,
                                process_status=process.process_status,
                            )
                        )
                        process_id = result.inserted_primary_key[0]
                        processes_added += 1
                        for name, value in process.metrics.items():
                            conn.execute(
                                insert(tables.metric_value).values(
                                    process_id=process_id, name=name, value=value
                                )
                            )
                            values_added += 1

    # Only now, with every fact committed, may Evidence go: a seed that
    # failed and rolled back keeps every file it read.
    deleted = tuple(
        path
        for path, (keep_days, newest) in flagged.items()
        if newest < now - timedelta(days=keep_days)
    )
    for path in deleted:
        path.unlink()
    return RunsSeedCount(runs_added, processes_added, values_added, deleted)


def _naive_utc(moment: datetime) -> datetime:
    """The moment as naive UTC, the store's clock convention.

    The parsers hand over aware UTC datetimes and callers may pass aware
    or naive ones; the stored timestamps are naive UTC either way
    (monitor_tables.py), so this is the shape they are all judged in.
    """
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


def _flagged_policies(conn, tables, job_key: str) -> list[tuple[str, int]]:
    """The Job's file Evidence sources flagged ``delete_after_parse``, as
    (glob, keep_days) pairs (decision 0006).

    The policy is the store's, so it is read from the store: a source not
    present (the store not seeded with its config, or carrying no
    ``evidence_retention`` row) is never flagged.
    """
    found = and_(
        tables.evidence_source.c.job_key == job_key,
        tables.evidence_source.c.kind == "file",
        tables.evidence_retention.c.delete_after_parse.is_(True),
    )
    query = (
        select(
            tables.evidence_source.c.location,
            tables.evidence_retention.c.keep_days,
        )
        .select_from(
            tables.evidence_source.join(
                tables.evidence_retention,
                tables.evidence_retention.c.evidence_source_id
                == tables.evidence_source.c.id,
            )
        )
        .where(found)
    )
    return [(location, keep_days) for location, keep_days in conn.execute(query)]


def _keep_days_for(path: Path, policies: list[tuple[str, int]]) -> int | None:
    """The keep_days window of the flagged source that owns the file.

    ``None`` when no flagged source's glob matches. A file may match
    several of the Job's globs; the longest window wins, so a file never
    goes before every flagged source that owns it would let it go.
    """
    name = str(path.resolve())
    return max(
        (keep_days for glob, keep_days in policies if fnmatch(name, glob)),
        default=None,
    )


def _exists(conn, table, found) -> bool:
    """Whether a row matching ``found`` is already in ``table``."""
    return conn.execute(select(table).where(found)).first() is not None
