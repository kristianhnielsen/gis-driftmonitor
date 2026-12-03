"""The monitor database's tables: what the monitor is told and what it found.

``monitor.db`` is the monitor's single store (decision 0004): the Jobs to watch,
where each Job's Evidence lives, and the Rules each Scan checks them against,
plus the recorded Run envelopes, their Processes, the Processes' Metric
values (GLOSSARY.md), and the findings the Scans record (decision 0007). These are
the store's first tables; more land with the feature work that needs them.

Processes and their Metric values reference their Run by a foreign key, and
the Run references its Job by a foreign key too — one database makes that
possible (decision 0004). All timestamps are UTC (SQLite stores them without the
offset; the values are UTC by convention). Metric values are integers:
counts, true/false as 0/1, durations in whole minutes. Metric rules are
scoped to the layer pair, with a NULL pair as the Job-wide default; because
SQLite treats NULLs as distinct in a UNIQUE index, keeping one Job-wide row
per (job_key, name) is the writers' job, not the index's (decision 0005).

Everything here is portable between dev SQLite and production SQL
Server: ``String`` lengths exist because SQL Server requires them (SQLite
ignores them), and constraints are named because SQL Server requires unique
names within a schema.
"""

from typing import NamedTuple

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy.engine import Engine

# The store's schema in the production SQL Server database (decision 0004).
MONITOR_SCHEMA = "driftmonitor"

# The only Process Statuses a Process can have (GLOSSARY.md). Uninterpretable
# Evidence is 'unknown', never 'failed'; a layer whose interval was not met is
# 'skipped', its recorded non-attempt.
PROCESS_STATUSES = ("success", "failed", "skipped", "unknown")


class MonitorTables(NamedTuple):
    """The monitor database's tables, bound to one MetaData."""

    metadata: MetaData
    job: Table
    evidence_source: Table
    evidence_retention: Table
    metric_definition: Table
    run: Table
    process: Table
    metric_value: Table
    finding: Table


def tables(schema: str | None = None) -> MonitorTables:
    """Build the monitor database's tables.

    ``schema`` is the production schema name (decision 0004); ``None`` leaves the
    tables unqualified, as development SQLite requires.
    """
    metadata = MetaData(schema=schema)
    job_key = f"{schema}.job.key" if schema else "job.key"
    evidence_source_id = (
        f"{schema}.evidence_source.id" if schema else "evidence_source.id"
    )
    run_id = f"{schema}.run.id" if schema else "run.id"
    process_id = f"{schema}.process.id" if schema else "process.id"
    status_values = ", ".join(f"'{status}'" for status in PROCESS_STATUSES)

    job = Table(
        "job",
        metadata,
        # The Job's stable text key. It never changes: renaming a Job changes
        # its display name only, because the recorded Runs reference this key.
        Column("key", String(100), primary_key=True),
        Column("name", String(200), nullable=False),
        # The Windows Server that hosts and schedules the Job, named by
        # the deployment's own configuration (config/jobs.json, decision 0009).
        Column("server", String(100), nullable=False),
        Column("description", String(2000)),
        Column("owner", String(200)),
        # Inactive (retired) Jobs keep their history but are never reported
        # as Missed. Server-side defaults so raw INSERTs in DB Browser for
        # SQLite get them too.
        Column("active", Boolean, nullable=False, server_default=true()),
        # Expected maximum interval between Runs, plus grace, in hours.
        Column("max_interval_h", Float, nullable=False),
        Column("grace_h", Float, nullable=False, server_default=text("0")),
        # How many standard deviations a Metric may stray from the Job's
        # recent history before it is flagged as an Anomaly.
        Column("anomaly_k", Float, nullable=False, server_default=text("3.0")),
        # The built-in parser that interprets this Job's Evidence: the per-Job
        # rules for recognising Runs and their Processes. Nullable: a Job can
        # be configured before its parser exists.
        Column("parser", String(100)),
    )

    evidence_source = Table(
        "evidence_source",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("job_key", String(100), ForeignKey(job_key), nullable=False),
        Column("kind", String(10), nullable=False),
        # kind 'file': a path or glob on a Server share; kind 'query': the SQL
        # text to run against the Job's own database.
        Column("location", String(4000), nullable=False),
        # kind 'query' only: the connection URL of the Job's own database.
        # No unique constraint on location: SQL Server cannot index
        # nvarchar(4000), so uniqueness is not enforceable portably.
        Column("connection_url", String(500)),
        CheckConstraint("kind IN ('file', 'query')", name="ck_evidence_source_kind"),
        CheckConstraint(
            "(kind = 'file' AND connection_url IS NULL)"
            " OR (kind = 'query' AND connection_url IS NOT NULL)",
            name="ck_evidence_source_kind_connection",
        ),
    )

    # A source's Evidence retention policy (decision 0006): its own table, not a
    # flag on the source, because the policy is more than yes/no — the flag
    # says a harvest may delete the source's files once their facts are
    # recorded, and keep_days says how long the files must stay first, so
    # the raw Evidence can still be checked against the recorded facts in
    # case of doubt. A source without a row here keeps its Evidence forever
    # (the default posture: Evidence is only ever read unless the store
    # says otherwise), and the policy means nothing for kind 'query'.
    evidence_retention = Table(
        "evidence_retention",
        metadata,
        Column("evidence_source_id", Integer, ForeignKey(evidence_source_id), primary_key=True),
        # Whether a harvest may delete the source's files at all — off by
        # default, like a Job's active flag. Server-side defaults so raw
        # INSERTs in DB Browser for SQLite get them too.
        Column("delete_after_parse", Boolean, nullable=False, server_default=false()),
        # How many days the source's files stay after their Run started:
        # 0 deletes right after the facts are recorded, 7 keeps a daily
        # Job's logs for the past week. A whole number of days, never
        # negative — the clock is the Run's own started_at (UTC), so the
        # window tracks the Evidence's age, not the harvest's.
        Column("keep_days", Integer, nullable=False, server_default=text("0")),
        CheckConstraint("keep_days >= 0", name="ck_evidence_retention_keep_days"),
    )

    metric_definition = Table(
        "metric_definition",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("job_key", String(100), ForeignKey(job_key), nullable=False),
        # The layer pair the rule is written against, matching the Process's
        # columns — the identity every Process of a layer carries, so a rule
        # can be written against it before any Run is recorded (decision 0005).
        # Both NULL: the Job-wide default for the Metric, judged against by
        # every layer without a rule of its own; a layer-pair rule overrides
        # it. SQLite treats NULLs as distinct in a UNIQUE index, so the index
        # cannot stop two Job-wide rows for the same (job_key, name): the
        # writers guard that themselves.
        Column("output_layer", String(200)),
        Column("source", String(200)),
        # The Metric's name, e.g. 'rows_inserted'. The recorded Metric values
        # reference it by convention; there is no foreign key, so a Metric
        # the Evidence contains is recorded even before its definition
        # exists. How to extract the Metric from a Run's Evidence lands with
        # the parser work that needs it.
        Column("name", String(100), nullable=False),
        # Optional absolute limits — the checked-metrics half of a Job's
        # Rules: a value below min_value or above max_value is flagged as an
        # Anomaly regardless of history. Integers, like the values they judge.
        Column("min_value", Integer),
        Column("max_value", Integer),
        UniqueConstraint(
            "job_key", "output_layer", "source", "name", name="uq_metric_definition_scope"
        ),
    )

    run = Table(
        "run",
        metadata,
        Column("id", Integer, primary_key=True),
        # The Job's stable text key. One database, so this is a real foreign
        # key (decision 0004).
        Column("job_key", String(100), ForeignKey(job_key), nullable=False),
        # The Run's deterministic identity, derived from its Evidence (e.g. the
        # datasync file pair's shared name timestamp). Recording the same
        # Evidence again hits uq_run_job_dedupe: the seed skips instead.
        Column("dedupe_id", String(200), nullable=False),
        # UTC.
        Column("started_at", DateTime, nullable=False),
        # NULL when the Evidence shows no end of the Run. A Run carries no
        # status of its own (decision 0003): what it did lives in its Processes.
        Column("ended_at", DateTime),
        UniqueConstraint("job_key", "dedupe_id", name="uq_run_job_dedupe"),
    )

    process = Table(
        "process",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("run_id", Integer, ForeignKey(run_id), nullable=False),
        # The layer pair the Process worked on: the Source synced into the
        # Output layer (GLOSSARY.md).
        Column("output_layer", String(200), nullable=False),
        Column("source", String(200), nullable=False),
        # The Process's Process Status (GLOSSARY.md).
        Column("process_status", String(10), nullable=False),
        CheckConstraint(f"process_status IN ({status_values})", name="ck_process_status"),
        UniqueConstraint("run_id", "output_layer", "source", name="uq_process_run_layer"),
    )

    metric_value = Table(
        "metric_value",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("process_id", Integer, ForeignKey(process_id), nullable=False),
        # The Metric's name, matching metric_definition by convention. A
        # Metric the Process's Evidence does not contain has no row here:
        # absent, not zero.
        Column("name", String(100), nullable=False),
        # An integer (GLOSSARY.md): counts, true/false as 0/1, durations in
        # whole minutes.
        Column("value", Integer, nullable=False),
        UniqueConstraint("process_id", "name", name="uq_metric_value_process_name"),
    )

    # A finding the monitor recorded: one Missed Run or one Anomaly
    # (GLOSSARY.md) — the Scan's durable, auditable judgement (decision 0007).
    # detected_at is the Scan's clock when it flagged the finding;
    # resolved_at says when a later Scan saw the condition ended — NULL
    # while the finding is open. An Anomaly names its offender: the
    # Process that broke the Rule, the Metric's name and the value that
    # broke it, judged against the Process Status, never replacing it.
    # A Missed has no Process and no Metric, so its process_id, name and
    # value are NULL — and because SQLite treats NULLs as distinct in a
    # UNIQUE index, the index cannot stop a second open Missed for the
    # same Job: the writers guard that themselves, like the Job-wide
    # Rules (uq_metric_definition_scope).
    finding = Table(
        "finding",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("job_key", String(100), ForeignKey(job_key), nullable=False),
        Column("kind", String(10), nullable=False),
        CheckConstraint("kind IN ('missed', 'anomaly')", name="ck_finding_kind"),
        CheckConstraint(
            "(kind = 'missed' AND process_id IS NULL AND name IS NULL"
            " AND value IS NULL)"
            " OR (kind = 'anomaly' AND process_id IS NOT NULL"
            " AND name IS NOT NULL AND value IS NOT NULL)",
            name="ck_finding_kind_shape",
        ),
        # The Process that broke the Rule (kind 'anomaly' only).
        Column("process_id", Integer, ForeignKey(process_id)),
        # The offending Metric's name and the value that broke the Rule
        # (kind 'anomaly' only).
        Column("name", String(100)),
        Column("value", Integer),
        # UTC: the Scan's clock when it flagged the finding.
        Column("detected_at", DateTime, nullable=False),
        # UTC; NULL while the finding is open.
        Column("resolved_at", DateTime),
        # The finding's story in words: what was flagged and what the
        # Judgement was measured against.
        Column("detail", String(2000)),
        UniqueConstraint("process_id", "name", name="uq_finding_process_name"),
    )

    return MonitorTables(
        metadata=metadata,
        job=job,
        evidence_source=evidence_source,
        evidence_retention=evidence_retention,
        metric_definition=metric_definition,
        run=run,
        process=process,
        metric_value=metric_value,
        finding=finding,
    )


def schema_for(engine: Engine) -> str | None:
    """The store's schema name on SQL Server; ``None`` on dev SQLite."""
    return MONITOR_SCHEMA if engine.dialect.name == "mssql" else None


def ensure(engine: Engine) -> None:
    """Create the store's tables if they are missing. Never drops or alters."""
    tables(schema_for(engine)).metadata.create_all(engine)
