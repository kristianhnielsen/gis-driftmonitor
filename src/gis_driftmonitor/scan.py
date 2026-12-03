"""The Scan: one pass of the monitor (GLOSSARY.md).

The Scan is the monitor's real harvesting pass — the thing the seed only
scaffolds for. Where the seed reads Evidence folders named in code,
``run_scan`` reads the store (decision 0007): every active Job's file Evidence
sources are looked up in the monitor database itself, so the pass runs
anywhere the store's connection URL (decision 0004) points — dev SQLite or the
production SQL Server schema alike. Each Job's sources are globs, so the
pass groups them by folder and hands each unique folder whole to the
Job's parser (the datasync parser pairs each ``.txt`` with its ``.csv``),
and every Run it records is judged right there: its Processes' Metric
values against the Job's Rules — the most specific Rule wins (decision 0005) —
so Anomalies land as findings the moment their facts do.

The pass's findings are durable, not derived on every view (decision 0007):
one ``finding`` row per Missed Run and per broken Rule limit, with the
pass's clock as ``detected_at``. A Missed is the Job's own arithmetic —
its last Run plus ``max_interval_h`` and ``grace_h`` against the clock —
so an overdue Job carries one open finding, not one per pass, and the
pass that finds the Job on schedule again resolves it.

Skips are reported, never silent: a Job with no parser or a parser that
is not built, a query-kind source (query harvesting is not built yet),
and an Evidence folder that cannot be read (an unreachable share) each
land in the result, and one bad Job never stops the others. A format
surprise is not a skip: the parsers fail loudly on Evidence the samples
do not document, and that ValueError aborts the whole pass — a
scheduled Scan that guessed would record fiction.

Evidence is only ever read, with the one exception the store owns
(decision 0006): a file source flagged ``delete_after_parse`` has its files
deleted once their facts are committed and their newest Run has aged
past the policy's ``keep_days`` window. The recording logic mirrors the
seed's rather than sharing it — an accepted duplication this round
(decision 0007).

Run one pass against the ``config/db.json`` store directly with::

    uv run python -m gis_driftmonitor.scan [--dry-run]
"""

import argparse
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatch
from pathlib import Path
from typing import NamedTuple

from sqlalchemy import and_, create_engine, func, insert, select, update
from sqlalchemy.engine import Connection, Engine

from gis_driftmonitor.database import monitor_tables
from gis_driftmonitor.evidence import datasync, partshoering
from gis_driftmonitor.settings import monitor_db_url

# The parser registry, keyed by the job.parser value (decision 0007): the
# one wiring the Scan needs, mirroring the seed's _HARVESTERS. A parser
# resolves Evidence facts per folder; the Job's parser column names it.
_PARSERS = {
    "datasync": datasync.runs,
    "partshoering": partshoering.runs,
}


class ScanCount(NamedTuple):
    """What one Scan pass recorded, by table — and every skip it made."""

    runs: int
    processes: int
    metric_values: int
    # Anomaly findings recorded this pass (kind 'anomaly' rows): one
    # per Metric value that broke its Rule.
    anomalies: int
    # Missed findings opened this pass (kind 'missed' rows).
    missed: int
    # Open Missed findings this pass resolved: Jobs that were overdue
    # and are on schedule again.
    missed_resolved: int
    # Every skip the pass made, human-readable: a Job without a parser,
    # a query source, an unreadable Evidence folder, an inactive Job.
    # One entry per skip, so a scheduled pass can be audited.
    skipped: tuple[str, ...]
    # The Evidence files deleted after their facts were committed
    # (decision 0006), like the seed's. Empty unless a source is flagged.
    evidence_deleted: tuple[Path, ...] = ()


def run_scan(
    engine: Engine, now: datetime | None = None, dry_run: bool = False
) -> ScanCount:
    """Run one Scan pass against the store.

    Creates the store's tables first if they are missing (the same
    development convenience as the seed; normally the store is
    hand-created). Reads every active Job's file Evidence sources from
    the store and records the Runs and Processes they document —
    idempotent through ``uq_run_job_dedupe``, so a re-scan of the same
    Evidence records nothing — judging each newly recorded Process's
    Metric values against the Job's Rules (decision 0005) and recording an
    Anomaly finding per broken limit. Runs recorded another way (the dev
    seed) are not re-judged: a Process is judged when the Scan records
    it. Then every active Job is checked for Missed: its last Run plus
    ``max_interval_h`` and ``grace_h`` against the clock — an inactive
    Job is never Missed, a never-run Job has no anchor and stays
    unjudged, an overdue Job carries one open finding, and the pass
    that finds a Job back on schedule resolves its open finding.

    ``now`` is the UTC clock the pass runs on — the Missed arithmetic
    and the findings' ``detected_at``; it defaults to the actual time
    and exists for the tests. ``dry_run`` runs the whole pass inside a
    transaction that rolls back: the returned counts say what the pass
    would commit, the store stays untouched, and no Evidence is deleted.

    Returns the pass's counts, its skips, and its deletions.
    """
    monitor_tables.ensure(engine)
    tables = monitor_tables.tables(monitor_tables.schema_for(engine))
    # The store's clock convention: timestamps are naive UTC
    # (monitor_tables.py), so the clock joins them in that shape.
    now = _naive_utc(now) if now is not None else _naive_utc(datetime.now(UTC))

    runs_added = processes_added = values_added = 0
    anomalies = misses = resolved = 0
    skipped: list[str] = []
    # Each flagged source's Evidence files this pass read, with the
    # window they are kept for and the newest Run each still documents
    # (decision 0006) — mirrored from the seed, not shared (decision 0007).
    flagged: dict[Path, tuple[int, datetime]] = {}

    with engine.connect() as conn:
        trans = conn.begin()
        try:
            jobs = conn.execute(
                select(tables.job).order_by(tables.job.c.key)
            ).all()
            for job in jobs:
                if not job.active:
                    skipped.append(
                        f"job '{job.key}': inactive (retired) — not scanned,"
                        " never Missed"
                    )
                    continue
                parser = _PARSERS.get(job.parser) if job.parser else None
                if parser is None:
                    if job.parser:
                        skipped.append(
                            f"job '{job.key}': parser '{job.parser}' is not built"
                        )
                    else:
                        skipped.append(f"job '{job.key}': no parser configured")
                    continue
                sources = conn.execute(
                    select(tables.evidence_source).where(
                        tables.evidence_source.c.job_key == job.key
                    )
                ).all()
                for source in sources:
                    if source.kind == "query":
                        skipped.append(
                            f"job '{job.key}': query Evidence source"
                            f" {source.id} is not harvested yet"
                        )
                # One harvest per folder: a Job's file sources are globs
                # (decision 0007), and a parser reads a whole directory.
                folders = sorted(
                    {Path(source.location).parent for source in sources
                     if source.kind == "file"}
                )
                policies = _flagged_policies(conn, tables, job.key)
                rules = _rules(conn, tables, job.key)
                for folder in folders:
                    try:
                        # Eager: the parsers are generators, and an
                        # unreadable folder fails on first read, inside
                        # this try — the OSError is an environment
                        # fact (an unreachable share), not a format
                        # surprise: report it and keep the pass going.
                        harvested = list(parser(folder))
                    except OSError as exc:
                        skipped.append(
                            f"job '{job.key}': Evidence folder {folder} is"
                            f" unreadable: {exc}"
                        )
                        continue
                    for facts, paths in harvested:
                        # Retention candidates first, whether this pass
                        # records the Run or an earlier one did (decision 0006).
                        for path in paths:
                            keep_days = _keep_days_for(path, policies)
                            if keep_days is None:
                                continue
                            resolved_path = path.resolve()
                            started = _naive_utc(facts.started_at)
                            _, newest = flagged.get(
                                resolved_path, (keep_days, started)
                            )
                            flagged[resolved_path] = (keep_days, max(newest, started))

                        found = and_(
                            tables.run.c.job_key == job.key,
                            tables.run.c.dedupe_id == facts.dedupe_id,
                        )
                        if conn.execute(select(tables.run).where(found)).first():
                            continue
                        result = conn.execute(
                            insert(tables.run).values(
                                job_key=job.key,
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
                                        process_id=process_id,
                                        name=name,
                                        value=value,
                                    )
                                )
                                values_added += 1
                                anomalies += _judge(
                                    conn,
                                    tables,
                                    job.key,
                                    process_id,
                                    (process.output_layer, process.source),
                                    name,
                                    value,
                                    rules,
                                    now,
                                )

            # Missed detection, after the harvest: the store's whole
            # history of each active Job judges it, not just this pass's
            # records (decision 0007).
            for job in jobs:
                if not job.active:
                    continue
                last = conn.execute(
                    select(func.max(tables.run.c.started_at)).where(
                        tables.run.c.job_key == job.key
                    )
                ).scalar()
                if last is None:
                    continue  # a never-run Job has no anchor (GLOSSARY.md)
                expected_by = last + timedelta(
                    hours=float(job.max_interval_h) + float(job.grace_h)
                )
                open_missed = conn.execute(
                    select(tables.finding).where(
                        and_(
                            tables.finding.c.job_key == job.key,
                            tables.finding.c.kind == "missed",
                            tables.finding.c.resolved_at.is_(None),
                        )
                    )
                ).first()
                if now > expected_by:
                    if open_missed is None:
                        conn.execute(
                            insert(tables.finding).values(
                                job_key=job.key,
                                kind="missed",
                                detected_at=now,
                                detail=(
                                    f"no Run since"
                                    f" {last:%Y-%m-%d %H:%M} UTC, expected by"
                                    f" {expected_by:%Y-%m-%d %H:%M} UTC"
                                    f" (max_interval {job.max_interval_h}h"
                                    f" + grace {job.grace_h}h)"
                                ),
                            )
                        )
                        misses += 1
                elif open_missed is not None:
                    conn.execute(
                        update(tables.finding)
                        .where(tables.finding.c.id == open_missed.id)
                        .values(resolved_at=now)
                    )
                    resolved += 1
        except BaseException:
            trans.rollback()
            raise
        if dry_run:
            trans.rollback()
        else:
            trans.commit()

    # Only now, with every fact committed, may Evidence go (decision 0006) —
    # and never on a dry run.
    deleted: tuple[Path, ...] = ()
    if not dry_run:
        deleted = tuple(
            path
            for path, (keep_days, newest) in flagged.items()
            if newest < now - timedelta(days=keep_days)
        )
        for path in deleted:
            path.unlink()
    return ScanCount(
        runs_added,
        processes_added,
        values_added,
        anomalies,
        misses,
        resolved,
        tuple(skipped),
        deleted,
    )


def _judge(
    conn: Connection,
    tables,
    job_key: str,
    process_id: int,
    pair: tuple[str, str],
    name: str,
    value: int,
    rules: tuple[dict, dict],
    now: datetime,
) -> int:
    """Judge one recorded Metric value against its Rule; record an Anomaly finding.

    The most specific Rule wins (decision 0005): the layer-pair Rule for the
    Process's pair and Metric replaces the Job-wide default entirely. A
    Metric with no Rule at any scope is unchecked, not broken; a Rule
    with neither limit judges nothing. Returns 1 when a finding was
    recorded, 0 otherwise — the value's Rule is judged once, when the
    Scan records it.
    """
    pair_rules, job_rules = rules
    limits = pair_rules.get((*pair, name))
    scope = "layer-pair rule"
    if limits is None:
        limits = job_rules.get(name)
        scope = "Job-wide rule"
    if limits is None:
        return 0
    low, high = limits
    if low is not None and value < low:
        detail = f"{name}={value} is below the {scope} floor {low}"
    elif high is not None and value > high:
        detail = f"{name}={value} is above the {scope} ceiling {high}"
    else:
        return 0
    conn.execute(
        insert(tables.finding).values(
            job_key=job_key,
            kind="anomaly",
            process_id=process_id,
            name=name,
            value=value,
            detected_at=now,
            detail=detail,
        )
    )
    return 1


def _rules(conn: Connection, tables, job_key: str) -> tuple[dict, dict]:
    """The Job's Metric Rules by scope: ``(layer-pair rules, Job-wide rules)``.

    Each scope maps to ``(min_value, max_value)`` pairs — the layer-pair
    rules keyed by ``(output_layer, source, name)``, the Job-wide by
    ``name``. Rules belong to their Job (decision 0004): one Job's Rules never
    judge another's Processes.
    """
    rows = conn.execute(
        select(tables.metric_definition).where(
            tables.metric_definition.c.job_key == job_key
        )
    ).all()
    pair_rules: dict[tuple[str, str, str], tuple] = {}
    job_rules: dict[str, tuple] = {}
    for rule in rows:
        if rule.output_layer is None and rule.source is None:
            job_rules[rule.name] = (rule.min_value, rule.max_value)
        else:
            pair_rules[(rule.output_layer, rule.source, rule.name)] = (
                rule.min_value,
                rule.max_value,
            )
    return pair_rules, job_rules


def _naive_utc(moment: datetime) -> datetime:
    """The moment as naive UTC, the store's clock convention (monitor_tables.py)."""
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


def _flagged_policies(conn, tables, job_key: str) -> list[tuple[str, int]]:
    """The Job's file Evidence sources flagged ``delete_after_parse``, as
    (glob, keep_days) pairs (decision 0006) — mirrored from the seed (decision 0007).

    The policy is the store's, so it is read from the store: a source
    not present (not configured, or carrying no ``evidence_retention``
    row) is never flagged.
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
    """The keep_days window of the flagged source that owns the file
    (decision 0006) — mirrored from the seed (decision 0007).

    ``None`` when no flagged source's glob matches. A file may match
    several of the Job's globs; the longest window wins, so a file never
    goes before every flagged source that owns it would let it go.
    """
    name = str(path.resolve())
    return max(
        (keep_days for glob, keep_days in policies if fnmatch(name, glob)),
        default=None,
    )


def _main() -> None:
    parser = argparse.ArgumentParser(
        description="Run one Scan pass against the store's config/db.json connection URL."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what the pass would record, without writing or deleting.",
    )
    args = parser.parse_args()
    result = run_scan(create_engine(monitor_db_url()), dry_run=args.dry_run)
    label = "Scan (dry run)" if args.dry_run else "Scan"
    print(
        f"{label}: {result.runs} runs,"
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


if __name__ == "__main__":
    _main()
