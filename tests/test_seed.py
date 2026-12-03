"""``seed.py`` — the development scaffolding that populates the store.

``seed_config`` fills the store with the two sample Jobs
``datasync`` and ``partshoering`` (placeholder values — their human
facts are still TODO in their NOTE.md files) and two invented Jobs;
``seed_runs`` records the Run envelopes and Processes the collected
samples document: the datasync Job's one Run and the partshoering Job's
four. Both are idempotent: re-running inserts nothing.

Like every deployment fact, the seed's configuration lives in a JSON
file, not the source (decision 0009); the tests run against the tracked
``tests/fixtures/seed.demo.json`` — the demo configuration whose Evidence
folders point at the repository's own synthetic samples. The minimal
generic schema example is the tracked ``config/seed.example.json``.
"""

import json
import shutil
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, delete, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.engine import Engine

import gis_driftmonitor.seed as seed
from gis_driftmonitor.database import monitor_tables

DATASYNC_SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "datasync"
PARTSHOERING_SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "partshoering"
# The tracked demo configuration: the public test suite runs against
# it, working against the repository's own synthetic samples; the
# minimal generic schema example is config/seed.example.json (decision 0009).
DEMO_SEED = Path(__file__).resolve().parent / "fixtures" / "seed.demo.json"


def seed_config(engine, evidence_dirs=None, seed_path=DEMO_SEED):
    """The seed's config step, against the tracked demo configuration."""
    return seed.seed_config(engine, evidence_dirs=evidence_dirs, seed_path=seed_path)


def seed_runs(engine, evidence_dirs=None, now=None, seed_path=DEMO_SEED):
    """The seed's runs step, against the tracked demo configuration."""
    return seed.seed_runs(engine, evidence_dirs=evidence_dirs, now=now, seed_path=seed_path)

# The datasync sample Run's times, as stored: SQLite keeps UTC datetimes
# without their offset (monitor_tables.py).
STARTED_UTC = datetime(2026, 11, 5, 12, 40, 33)
ENDED_UTC = datetime(2026, 11, 5, 13, 35, 38)

# The first partshoering sample Run's times, stored the same way.
# Started 2099-02-01 05:56:09 local time (CET, UTC+1), ended 05:59:08.
PARTSHOERING_STARTED = datetime(2099, 2, 1, 4, 56, 9)
PARTSHOERING_ENDED = datetime(2099, 2, 1, 4, 59, 8)

# The partshoering Job's four sample Runs (NOTE.md), by dedupe identity.
PARTSHOERING_DEDUPE_IDS = {
    "2099-02-01T05:56:09",
    "2099-02-02T05:56:22",
    "2099-02-03T05:56:17",
    "2099-02-03T13:52:46",
}


@pytest.fixture()
def samples(tmp_path: Path) -> dict[str, Path]:
    """Throwaway copies of both sample Jobs' Evidence, for the seed to read."""
    copied = {
        "datasync": tmp_path / "samples" / "datasync",
        "partshoering": tmp_path / "samples" / "partshoering",
    }
    shutil.copytree(DATASYNC_SAMPLES, copied["datasync"])
    shutil.copytree(PARTSHOERING_SAMPLES, copied["partshoering"])
    return copied


@pytest.fixture()
def engine(tmp_path: Path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'monitor.db').as_posix()}")
    yield engine
    engine.dispose()


def _all(engine: Engine, table) -> list:
    with engine.connect() as conn:
        return conn.execute(select(table)).all()


def test_seed_config_seeds_the_sample_jobs_and_invented_jobs(engine, samples):
    seeded = seed_config(engine, evidence_dirs=samples)
    tables = monitor_tables.tables()

    # The override replaces the Jobs' Evidence folders entirely, so the
    # store holds one source per glob of the tests' sample folders.
    assert (
        seeded.jobs,
        seeded.evidence_sources,
        seeded.evidence_retentions,
        seeded.metric_definitions,
    ) == (
        4,
        6,
        4,
        15,
    )

    jobs = _all(engine, tables.job)
    assert {job.key for job in jobs} == {
        "datasync",
        "partshoering",
        "fot-export",
        "geodata-backup",
    }
    datasync = next(job for job in jobs if job.key == "datasync")
    assert (datasync.parser, datasync.server, datasync.active) == (
        "datasync",
        "SERVER-A",  # placeholder: the real Server is TODO in NOTE.md
        True,
    )
    partshoering = next(job for job in jobs if job.key == "partshoering")
    assert (partshoering.parser, partshoering.server, partshoering.active) == (
        "partshoering",
        "SERVER-A",  # placeholder: the real Server is TODO in NOTE.md
        True,
    )
    # The invented Jobs exercise a query source and a retired Job.
    assert next(job for job in jobs if job.key == "geodata-backup").active is False

    sources = _all(engine, tables.evidence_source)
    # One file source per Evidence glob of the Jobs' folders — and every
    # one of them lands a retention policy alongside it (decision 0006): a
    # window with the switch off, the sample sources with the placeholder
    # decade window and the invented fot-export source with the week it
    # demonstrates. The query source and the retired Job's files carry
    # no policy row: Evidence kept forever by absence.
    assert sorted(
        source.location for source in sources if source.job_key == "datasync"
    ) == sorted(
        [
            str(samples["datasync"].resolve() / "DataSync*.csv"),
            str(samples["datasync"].resolve() / "DataSync*.txt"),
        ]
    )
    assert [source.location for source in sources if source.job_key == "partshoering"] == [
        str(samples["partshoering"].resolve() / "log_partshoering*.log")
    ]
    by_id = {source.id: source for source in sources}
    retentions = {
        by_id[policy.evidence_source_id].location: (
            policy.delete_after_parse,
            policy.keep_days,
        )
        for policy in _all(engine, tables.evidence_retention)
    }
    # Deletion is off on every seeded policy: the flag is the store's
    # to flip, and the seed never switches it on (decision 0006).
    assert retentions == {
        str(samples["datasync"].resolve() / "DataSync*.csv"): (False, 3650),
        str(samples["datasync"].resolve() / "DataSync*.txt"): (False, 3650),
        str(samples["partshoering"].resolve() / "log_partshoering*.log"): (
            False,
            3650,
        ),
        r"\\SERVER-B\logs\FotUdtraek*.log": (False, 7),
    }
    fot_export = [source for source in sources if source.job_key == "fot-export"]
    assert {source.kind for source in fot_export} == {"file", "query"}
    assert next(source for source in fot_export if source.kind == "query").connection_url

    # The partshoering Job's rules follow the same demonstrative pattern
    # as the datasync Job's below.
    assert {
        (
            metric.job_key,
            metric.output_layer,
            metric.source,
            metric.name,
            metric.min_value,
            metric.max_value,
        )
        for metric in _all(engine, tables.metric_definition)
    } == {
        # The datasync Job's Job-wide rules, judged against by every layer
        # without a rule of its own...
        ("datasync", None, None, "rows_inserted", 0, 13500),
        ("datasync", None, None, "errors", None, 0),
        ("datasync", None, None, "duration_min", None, None),
        # ...and the layer-pair rules, each overriding the Job-wide rule
        # for its Metric on its layer pair — the most specific rule wins
        # (decision 0005). The sample Run satisfies the first and breaks the
        # other three.
        ("datasync", "SYNTHETIC.PLAN_TEST.LAYER_001", "synthetic/plan_feature_001", "rows_inserted", 10000, None),
        ("datasync", "SYNTHETIC.VAND_TEST.LAYER_004", "synthetic/vand_feature_004", "rows_inserted", 500, None),
        ("datasync", "SYNTHETIC.PLAN_TEST.LAYER_097", "synthetic/plan_feature_097", "rows_inserted", 100, None),
        ("datasync", "SYNTHETIC.DRIFT_TEST.LAYER_112", "synthetic/drift_feature_112", "rows_inserted", 500, None),
        # The partshoering Job's Job-wide rules...
        ("partshoering", None, None, "rows_inserted", 0, 15000),
        ("partshoering", None, None, "duration_min", None, None),
        # ...and its layer-pair rules, replacing the Job-wide rule for
        # their Metric on their layer pair (decision 0005).
        ("partshoering", "SYNTHETIC.PARTY_TEST.TABLE_001", "SYNTHETIC.SRC_TEST.VIEW_001", "rows_inserted", 120000, None),
        ("partshoering", "SYNTHETIC.PARTY_TEST.TABLE_005", "SYNTHETIC.SRC_TEST.VIEW_005", "rows_inserted", 80000, None),
        ("partshoering", "SYNTHETIC.PARTY_TEST.TABLE_006", "SYNTHETIC.SRC_TEST.VIEW_006", "rows_inserted", 6500, None),
        ("fot-export", None, None, "rows_exported", 0, None),
        ("geodata-backup", None, None, "backup_size_mb", None, None),
        ("geodata-backup", None, None, "duration_min", None, 120),
    }


def test_seed_config_re_run_inserts_nothing(engine, samples):
    seed_config(engine, samples)
    tables = monitor_tables.tables()
    before = [
        len(_all(engine, table))
        for table in (
            tables.job,
            tables.evidence_source,
            tables.evidence_retention,
            tables.metric_definition,
        )
    ]

    seeded = seed_config(engine, samples)

    assert seeded == (0, 0, 0, 0)
    after = [
        len(_all(engine, table))
        for table in (
            tables.job,
            tables.evidence_source,
            tables.evidence_retention,
            tables.metric_definition,
        )
    ]
    assert after == before == [4, 6, 4, 15]


def test_seed_config_registers_every_evidence_folder_by_default(tmp_path, monkeypatch):
    """Without overrides, the seed registers the folders its own
    configuration states: a working-directory ``config/seed.json``
    copied from the tracked demo configuration, resolved against the
    working directory like the store itself (decision 0009)."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config").mkdir()
    shutil.copy(DEMO_SEED, tmp_path / "config" / "seed.json")
    for folder in ("datasync", "partshoering"):
        (tmp_path / "samples" / folder).mkdir(parents=True)
    engine = create_engine(f"sqlite:///{(tmp_path / 'monitor.db').as_posix()}")
    try:
        seeded = seed.seed_config(engine)
    finally:
        engine.dispose()
    tables = monitor_tables.tables()

    assert seeded.evidence_sources == 6  # 2 datasync globs + 1 + the invented 3
    # One retention policy per file source with a window (decision 0006): the
    # 2 datasync globs, the partshoering one, and the invented
    # fot-export's — the query source and the retired Job's carry none.
    assert seeded.evidence_retentions == 4
    datasync = sorted(
        source.location
        for source in _all(engine, tables.evidence_source)
        if source.job_key == "datasync"
    )
    assert datasync == sorted(
        str((tmp_path / "samples" / "datasync").resolve() / pattern)
        for pattern in ("DataSync*.csv", "DataSync*.txt")
    )
    partshoering = [
        source.location
        for source in _all(engine, tables.evidence_source)
        if source.job_key == "partshoering"
    ]
    assert partshoering == [
        str((tmp_path / "samples" / "partshoering").resolve() / "log_partshoering*.log")
    ]


def test_seed_runs_records_the_sample_runs_and_their_processes(engine, samples):
    seeded = seed_runs(engine, samples)
    tables = monitor_tables.tables()

    # The datasync Job's one Run (120 Processes; 76 attempted × 3 Metrics
    # each, the 44 skipped Processes carry none) and the partshoering
    # Job's four Runs (7 Processes × 2 Metrics each).
    assert (seeded.runs, seeded.processes, seeded.metric_values) == (5, 148, 284)

    runs = _all(engine, tables.run)
    (datasync_run,) = [run for run in runs if run.job_key == "datasync"]
    assert datasync_run.dedupe_id == "2026-11-05T13:40:33"
    assert (datasync_run.started_at, datasync_run.ended_at) == (STARTED_UTC, ENDED_UTC)

    partshoering_runs = [run for run in runs if run.job_key == "partshoering"]
    assert {run.dedupe_id for run in partshoering_runs} == PARTSHOERING_DEDUPE_IDS
    first_pass = next(
        run for run in partshoering_runs if run.dedupe_id == "2099-02-01T05:56:09"
    )
    assert (first_pass.started_at, first_pass.ended_at) == (
        PARTSHOERING_STARTED,
        PARTSHOERING_ENDED,
    )

    statuses = [process.process_status for process in _all(engine, tables.process)]
    # 64 datasync successes plus the partshoering Job's 28.
    assert statuses.count("success") == 64 + 28
    assert statuses.count("failed") == 12
    assert statuses.count("skipped") == 44

    values = _all(engine, tables.metric_value)
    # Every partshoering Process carries both its Metrics: the 4 × 7
    # passes' rows fetched, and their durations in whole minutes.
    rows_inserted = [value.value for value in values if value.name == "rows_inserted"]
    assert len(rows_inserted) == 76 + 28
    assert sum(rows_inserted) == 449629 + 929448
    errors = [value.value for value in values if value.name == "errors"]
    # The Errors Metric is the log's FEJL line count: one per failed
    # layer — the sample CSV's per-layer AntalFEJL is no longer Evidence.
    assert sum(errors) == 12
    durations = [value.value for value in values if value.name == "duration_min"]
    # Metric values are integers (GLOSSARY.md): every attempted Process,
    # both Jobs, carries its duration in whole minutes.
    assert len(durations) == 76 + 28
    assert all(isinstance(duration, int) for duration in durations)


def test_seed_runs_re_run_inserts_nothing(engine, samples):
    seed_runs(engine, samples)
    tables = monitor_tables.tables()

    seeded = seed_runs(engine, samples)

    assert (seeded.runs, seeded.processes, seeded.metric_values) == (0, 0, 0)
    assert len(_all(engine, tables.run)) == 5
    assert len(_all(engine, tables.process)) == 148
    assert len(_all(engine, tables.metric_value)) == 284


def test_seed_runs_harvests_every_folder_of_a_job(tmp_path, engine):
    """A Job's override can name several folders — the production
    Evidence lives beside the samples, one source per folder."""
    first = tmp_path / "a"
    second = tmp_path / "b"
    empty = tmp_path / "empty"
    for folder in (first, second, empty):
        folder.mkdir()
    shutil.copy(PARTSHOERING_SAMPLES / "log_partshoering_2099-02-01.log", first)
    shutil.copy(PARTSHOERING_SAMPLES / "log_partshoering_2099-02-02.log", second)

    seeded = seed_runs(engine, {"datasync": empty, "partshoering": (first, second)})

    assert seeded.runs == 2
    assert seeded.processes == 2 * 7
    assert seeded.metric_values == 2 * 7 * 2


def _flag_file_sources(engine: Engine, job_key: str, keep_days: int = 0) -> None:
    """Give every file Evidence source of the Job a retention policy that
    flags delete_after_parse, with the given keep_days window — 0 days
    deletes right after recording, the old boolean's behaviour. The
    seeded placeholder policy is replaced, not duplicated."""
    tables = monitor_tables.tables()
    with engine.begin() as conn:
        ids = [
            source_id
            for (source_id,) in conn.execute(
                select(tables.evidence_source.c.id).where(
                    tables.evidence_source.c.job_key == job_key,
                    tables.evidence_source.c.kind == "file",
                )
            )
        ]
        conn.execute(
            delete(tables.evidence_retention).where(
                tables.evidence_retention.c.evidence_source_id.in_(ids)
            )
        )
        conn.execute(
            insert(tables.evidence_retention),
            [
                {
                    "evidence_source_id": source_id,
                    "delete_after_parse": True,
                    "keep_days": keep_days,
                }
                for source_id in ids
            ],
        )


def _keep_forever(engine: Engine, job_key: str) -> None:
    """Take the Job's file sources back to policy-free: no ``evidence_retention``
    row, Evidence kept forever — the store's default posture (decision 0006).

    The tests with a 2099 clock use this to keep the datasync Job out of
    the story entirely, so they exercise only the flagged Job's window."""
    tables = monitor_tables.tables()
    with engine.begin() as conn:
        conn.execute(
            delete(tables.evidence_retention).where(
                tables.evidence_retention.c.evidence_source_id.in_(
                    select(tables.evidence_source.c.id).where(
                        tables.evidence_source.c.job_key == job_key,
                        tables.evidence_source.c.kind == "file",
                    )
                )
            )
        )


def _evidence_files(samples: dict[str, Path]) -> list[Path]:
    """Both sample Jobs' Evidence files, as the seed reads them."""
    return sorted(
        path
        for directory in samples.values()
        for path in directory.iterdir()
        if path.suffix.lower() in (".txt", ".csv", ".log")
    )


def test_seed_runs_keeps_the_evidence_within_its_seeded_window(engine, samples):
    """The seeded policies carry windows but never the switch (decision 0006):
    deletion is off on every one of them, so a seed of the samples
    deletes nothing — the flag is the store's to flip."""
    seed_config(engine, samples)

    seeded = seed_runs(engine, samples)

    assert seeded.evidence_deleted == ()
    assert all(path.exists() for path in _evidence_files(samples))


def test_seed_runs_deletes_flagged_evidence_after_recording(engine, samples):
    seed_config(engine, samples)
    _flag_file_sources(engine, "datasync")
    _flag_file_sources(engine, "partshoering")

    # The samples' dates are decades apart, so the clock is the test's:
    # a month after the 2099 passes (and long after the 2026 datasync
    # Run) everything a flagged source owns has aged past its window.
    seeded = seed_runs(engine, samples, now=datetime(2099, 3, 1))

    # The datasync Job's pair and the partshoering Job's three daily
    # logs, in harvest order; a Run is only recorded once its facts are
    # committed, so the deletion can only follow them.
    assert seeded.evidence_deleted == (
        samples["datasync"] / "DataSyncSyntetisk20261105_1340.txt",
        samples["datasync"] / "DataSyncSyntetisk20261105_1340.csv",
        samples["partshoering"] / "log_partshoering_2099-02-01.log",
        samples["partshoering"] / "log_partshoering_2099-02-02.log",
        samples["partshoering"] / "log_partshoering_2099-02-03.log",
    )
    assert not any(path.exists() for path in seeded.evidence_deleted)
    # NOTE.md is not Evidence (its name carries no timestamp): never read,
    # never deleted.
    assert (samples["datasync"] / "NOTE.md").exists()
    assert (samples["partshoering"] / "NOTE.md").exists()


def test_a_flagged_source_deletes_only_its_own_files(engine, samples):
    """The policy lives on the source, not on the Job or the directory.

    The datasync Job's .txt source is flagged without its .csv partner,
    so only the .txt goes — the .csv keeps recording nothing being
    flagged for it.
    """
    seed_config(engine, samples)
    tables = monitor_tables.tables()
    with engine.begin() as conn:
        source_id = conn.execute(
            select(tables.evidence_source.c.id).where(
                tables.evidence_source.c.location.endswith(".txt")
            )
        ).scalar_one()
        # Override the seeded placeholder policy, not duplicate it: one
        # policy per source (decision 0006).
        conn.execute(
            update(tables.evidence_retention)
            .where(tables.evidence_retention.c.evidence_source_id == source_id)
            .values(delete_after_parse=True, keep_days=0)
        )

    seeded = seed_runs(engine, samples, now=datetime(2026, 11, 6))

    assert seeded.evidence_deleted == (
        samples["datasync"] / "DataSyncSyntetisk20261105_1340.txt",
    )
    assert (samples["datasync"] / "DataSyncSyntetisk20261105_1340.csv").exists()


def test_flagged_evidence_is_kept_for_its_window(engine, samples):
    """keep_days holds a flagged source's files for the window, so the
    raw Evidence can still be checked against the recorded facts in
    case of doubt (decision 0006).

    Five days after the datasync sample Run (2026-11-05) its files are
    still there; three weeks after, they have aged past the week-long
    window and go.
    """
    seed_config(engine, samples)
    _flag_file_sources(engine, "datasync", keep_days=7)

    kept = seed_runs(engine, samples, now=datetime(2026, 11, 10))

    assert kept.evidence_deleted == ()
    assert all(path.exists() for path in _evidence_files(samples))

    aged = seed_runs(engine, samples, now=datetime(2026, 11, 27))

    assert aged.evidence_deleted == (
        samples["datasync"] / "DataSyncSyntetisk20261105_1340.txt",
        samples["datasync"] / "DataSyncSyntetisk20261105_1340.csv",
    )
    # The partshoering Job carries no policy: its Evidence stays — and so
    # does NOTE.md, which is not Evidence (no timestamp in its name).
    assert (samples["partshoering"] / "log_partshoering_2099-02-03.log").exists()
    assert (samples["datasync"] / "NOTE.md").exists()


def test_a_file_documenting_several_runs_goes_with_its_newest(engine, samples):
    """A file is kept as long as any of its Runs is within the window.

    The partshoering log of 2099-02-03 documents two passes (05:56 and
    13:52 UTC): a week later its morning pass has aged past the 7-day
    window but its midday pass has not, so the file stays — only once
    its newest Run ages out does the file go.
    """
    seed_config(engine, samples)
    _flag_file_sources(engine, "partshoering", keep_days=7)
    _keep_forever(engine, "datasync")

    first = seed_runs(engine, samples, now=datetime(2099, 2, 8, 4))

    assert first.evidence_deleted == ()
    assert all(path.exists() for path in _evidence_files(samples))

    midday_kept = seed_runs(engine, samples, now=datetime(2099, 2, 10, 5))

    # The two single-pass logs have aged out; the double log stays,
    # still documenting a Run within the window.
    assert midday_kept.evidence_deleted == (
        samples["partshoering"] / "log_partshoering_2099-02-01.log",
        samples["partshoering"] / "log_partshoering_2099-02-02.log",
    )
    assert (samples["partshoering"] / "log_partshoering_2099-02-03.log").exists()

    newest_aged = seed_runs(engine, samples, now=datetime(2099, 2, 10, 13))

    assert newest_aged.evidence_deleted == (
        samples["partshoering"] / "log_partshoering_2099-02-03.log",
    )


def test_a_policy_flipped_after_recording_still_deletes_aged_out_evidence(engine, samples):
    """The window is judged when the Evidence is read, not when its Run
    was recorded.

    The policy lands after the Evidence is already in the store:
    re-running the seed records nothing new, but the aged-out files
    still go — their facts were committed long before (decision 0006).
    """
    seed_config(engine, samples)
    seed_runs(engine, samples)
    _flag_file_sources(engine, "partshoering")
    _keep_forever(engine, "datasync")

    seeded = seed_runs(engine, samples, now=datetime(2099, 3, 1))

    assert (seeded.runs, seeded.processes, seeded.metric_values) == (0, 0, 0)
    assert seeded.evidence_deleted == (
        samples["partshoering"] / "log_partshoering_2099-02-01.log",
        samples["partshoering"] / "log_partshoering_2099-02-02.log",
        samples["partshoering"] / "log_partshoering_2099-02-03.log",
    )
    # The datasync Job carries no policy: its Evidence stays.
    assert all(path.exists() for path in _evidence_files(samples)[:2])


def test_a_failed_seed_keeps_flagged_evidence(engine, samples):
    """A seed whose transaction fails deletes nothing, however flagged.

    The datasync Job's facts are inserted before the partshoering Job's
    Run envelope aborts the whole transaction — so the seed fails with
    its Evidence read but nothing committed, and every file must stay:
    deletion happens only after the commit.
    """
    seed_config(engine, samples)
    _flag_file_sources(engine, "datasync")
    _flag_file_sources(engine, "partshoering")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TRIGGER abort_partshoering_runs BEFORE INSERT ON run"
            " WHEN NEW.job_key = 'partshoering'"
            " BEGIN SELECT RAISE(ABORT, 'partshoering runs must not land'); END"
        )

    with pytest.raises(IntegrityError, match="partshoering runs must not land"):
        seed_runs(engine, samples, now=datetime(2099, 3, 1))

    assert all(path.exists() for path in _evidence_files(samples))


def _judged(engine: Engine, job_key: str) -> set[tuple[str, str, str]]:
    """One Job's seeded Runs judged against its seeded Rules — the broken pairs.

    A minimal reading of the store for these tests — the Anomaly work
    settles the real judgement semantics: each Metric value is judged by
    the most specific Rule for its layer pair and Metric, a layer-pair
    Rule replacing the Job-wide default entirely (decision 0005); a Metric with
    no Rule at any scope is unchecked, not broken. Rules belong to their
    Job (decision 0004: one store, per-Job configuration), so a Job's Rules
    never judge another Job's Processes. Returns the (output_layer,
    source, Metric) pairs of the given Job's Processes that break a Rule.
    """
    tables = monitor_tables.tables()
    with engine.connect() as conn:
        runs = conn.execute(select(tables.run)).all()
        processes = conn.execute(select(tables.process)).all()
        values = conn.execute(select(tables.metric_value)).all()
        rules = conn.execute(
            select(tables.metric_definition).where(
                tables.metric_definition.c.job_key == job_key
            )
        ).all()

    job_of = {run.id: run.job_key for run in runs}
    scope_of = {
        process.id: (job_of[process.run_id], process.output_layer, process.source)
        for process in processes
        if job_of[process.run_id] == job_key
    }
    limits_by = {
        (rule.job_key, rule.output_layer, rule.source, rule.name): (
            rule.min_value,
            rule.max_value,
        )
        for rule in rules
    }

    broken = set()
    for value in values:
        scope = scope_of.get(value.process_id)
        if scope is None:
            continue  # another Job's value: this Job's Rules never judge it
        limits = limits_by.get((*scope, value.name))
        if limits is None:
            limits = limits_by.get((scope[0], None, None, value.name))
        if limits is None:
            continue
        low, high = limits
        if (low is not None and value.value < low) or (
            high is not None and value.value > high
        ):
            broken.add((scope[1], scope[2], value.name))
    return broken


def test_seeded_rules_judge_the_seeded_run(engine, samples):
    """The seed's Rules judge their own Job's Runs: some hold, some are broken.

    The seeded Metric Rules are the future Scan's input — the Anomaly work
    settles the judgement semantics — so this test spells out, for the
    Runs the datasync samples document, exactly which Processes break
    which Rule. The judging here is the store's reading of decision 0005: the
    most specific Rule wins, so a layer-pair Rule replaces the Job-wide
    Rule for its Metric entirely. The partshoering Job's Runs are judged
    by their own Rules in the test below.
    """
    seed_config(engine, samples)
    seed_runs(engine, samples)

    broken = _judged(engine, "datasync")

    assert broken == {
        # The Job-wide errors ceiling: every one of the Run's 12 failed
        # Processes (eleven with 1 error, one with 3).
        ("SYNTHETIC.TRAFIK_TEST.LAYER_007", "synthetic/trafik_feature_007", "errors"),
        ("SYNTHETIC.DRIFT_TEST.LAYER_016", "synthetic/drift_feature_016", "errors"),
        ("SYNTHETIC.PLAN_TEST.LAYER_025", "synthetic/plan_feature_025", "errors"),
        ("SYNTHETIC.NATUR_TEST.LAYER_034", "synthetic/natur_feature_034", "errors"),
        ("SYNTHETIC.VEJ_TEST.LAYER_043", "synthetic/vej_feature_043", "errors"),
        ("SYNTHETIC.VAND_TEST.LAYER_052", "synthetic/vand_feature_052", "errors"),
        ("SYNTHETIC.BYG_TEST.LAYER_061", "synthetic/byg_feature_061", "errors"),
        ("SYNTHETIC.MILJOE_TEST.LAYER_070", "synthetic/miljoe_feature_070", "errors"),
        ("SYNTHETIC.TRAFIK_TEST.LAYER_079", "synthetic/trafik_feature_079", "errors"),
        ("SYNTHETIC.DRIFT_TEST.LAYER_088", "synthetic/drift_feature_088", "errors"),
        ("SYNTHETIC.PLAN_TEST.LAYER_097", "synthetic/plan_feature_097", "errors"),
        ("SYNTHETIC.NATUR_TEST.LAYER_106", "synthetic/natur_feature_106", "errors"),
        # The Job-wide rows_inserted ceiling: the Run's six full-reload-sized
        # imports (14061-14615 rows).
        ("SYNTHETIC.MILJOE_TEST.LAYER_022", "synthetic/miljoe_feature_022", "rows_inserted"),
        ("SYNTHETIC.TRAFIK_TEST.LAYER_031", "synthetic/trafik_feature_031", "rows_inserted"),
        ("SYNTHETIC.NATUR_TEST.LAYER_058", "synthetic/natur_feature_058", "rows_inserted"),
        ("SYNTHETIC.VEJ_TEST.LAYER_059", "synthetic/vej_feature_059", "rows_inserted"),
        ("SYNTHETIC.BYG_TEST.LAYER_085", "synthetic/byg_feature_085", "rows_inserted"),
        ("SYNTHETIC.VAND_TEST.LAYER_092", "synthetic/vand_feature_092", "rows_inserted"),
        # The three broken layer-pair floors: 437, 24 and 223 rows.
        ("SYNTHETIC.VAND_TEST.LAYER_004", "synthetic/vand_feature_004", "rows_inserted"),
        ("SYNTHETIC.PLAN_TEST.LAYER_097", "synthetic/plan_feature_097", "rows_inserted"),
        ("SYNTHETIC.DRIFT_TEST.LAYER_112", "synthetic/drift_feature_112", "rows_inserted"),
    }
    # LAYER_001's 13,815 rows sit above the Job-wide 13,500 ceiling, but its
    # layer-pair Rule (floor 10,000, no ceiling) replaces that Rule — the
    # most specific Rule wins (decision 0005) — so it is not broken.
    assert (
        "SYNTHETIC.PLAN_TEST.LAYER_001",
        "synthetic/plan_feature_001",
        "rows_inserted",
    ) not in broken


def test_seeded_rules_judge_the_seeded_partshoering_runs(engine, samples):
    """The partshoering Job's Rules judge its four Runs, pass by pass.

    The sample Runs are all successful full passes (NOTE.md), so the
    demonstrative Rules are the only thing that can break here — and the
    broken pairs are the same in every one of the four passes. A set
    cannot count the passes; the counting lives in the broken Metric
    values, four per pair below.
    """
    seed_config(engine, samples)
    seed_runs(engine, samples)

    broken = _judged(engine, "partshoering")

    assert broken == {
        # The Job-wide 15,000 ceiling: the TABLE_002 layer moves
        # 17,192–17,341 rows in every pass, and it is the one layer above
        # the ceiling without a layer-pair rule of its own.
        (
            "SYNTHETIC.PARTY_TEST.TABLE_002",
            "SYNTHETIC.SRC_TEST.VIEW_002",
            "rows_inserted",
        ),
        # The one broken layer-pair floor: the TABLE_006 layer is expected
        # to move at least 6,500 rows, but every pass moves 6,018–6,072.
        (
            "SYNTHETIC.PARTY_TEST.TABLE_006",
            "SYNTHETIC.SRC_TEST.VIEW_006",
            "rows_inserted",
        ),
    }
    # The two big layers escape the Job-wide ceiling through their
    # layer-pair rules: TABLE_001's 123,840–124,731 rows satisfy its floor
    # of 120,000 with no ceiling, and TABLE_005's 80,791–81,603 its
    # floor of 80,000 (decision 0005: the most specific Rule wins) — so
    # neither is broken, and every duration is 0 or 1 whole minutes,
    # judged by no limit at all.
    assert not any(
        pair[0] in ("SYNTHETIC.PARTY_TEST.TABLE_001", "SYNTHETIC.PARTY_TEST.TABLE_005")
        for pair in broken
    )
    assert all(pair[2] != "duration_min" for pair in broken)


def test_a_metric_with_no_rule_at_all_is_recorded_but_not_judged(engine, samples):
    """A Metric with neither a layer-pair Rule nor the Job-wide default.

    The store records Metric values by name-convention only — no foreign
    key to metric_definition (monitor_tables.py) — so a Metric can be
    recorded before any Rule exists for it. That is the seeded data's own
    future: rows_deleted (the CSV's Slettet column) is pending NOTE.md's
    -1 question, and when its extraction lands it will be recorded with no
    Rule until one is added. Such a value is unchecked, not broken — and
    so are the 44 skipped Processes, whose Metrics are absent rather than
    zero (GLOSSARY.md): a Rule cannot judge a value that is not there.
    """
    seed_config(engine, samples)
    seed_runs(engine, samples)
    tables = monitor_tables.tables()

    # The sample Run's one real deletion count (CSV Slettet = 28), recorded
    # as the Metric the datasync Job has no Rule for — at any scope.
    with engine.begin() as conn:
        process = conn.execute(
            select(tables.process).where(
                tables.process.c.source == "synthetic/vej_feature_019"
            )
        ).first()
        conn.execute(
            insert(tables.metric_value).values(
                process_id=process.id, name="rows_deleted", value=28
            )
        )

    # The store accepts it: a Metric value needs no definition to land.
    values = _all(engine, tables.metric_value)
    assert next(value.value for value in values if value.name == "rows_deleted") == 28
    # No datasync Rule exists for the name — neither Job-wide nor for any
    # layer pair.
    rules = [
        rule for rule in _all(engine, tables.metric_definition) if rule.job_key == "datasync"
    ]
    assert not any(rule.name == "rows_deleted" for rule in rules)
    # So the judging leaves it alone: unchecked is not broken.
    assert not any(
        pair[2] == "rows_deleted" for pair in _judged(engine, "datasync")
    )
