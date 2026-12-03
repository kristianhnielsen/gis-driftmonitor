"""``scan.py`` — the monitor's harvesting pass.

``run_scan`` reads the store's own configuration (not folders named in
code, like the seed) and records the Runs and Processes every active
Job's file Evidence documents — idempotently, through
``uq_run_job_dedupe`` — judging each newly recorded Process's Metric
values against its Job's Rules (decision 0005) into durable ``finding`` rows
(decision 0007), and checking each active Job for Missed: one open finding
while overdue, resolved by the pass that finds the Job on schedule
again. Skips are reported, never silent; format surprises stay loud.
"""

import shutil
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, delete, insert, select, update
from sqlalchemy.engine import Engine

import gis_driftmonitor.seed as seed
from gis_driftmonitor.database import monitor_tables
from gis_driftmonitor.scan import run_scan

DATASYNC_SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "datasync"
PARTSHOERING_SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "partshoering"
# The tracked demo seed configuration the tests run against (decision 0009).
DEMO_SEED = Path(__file__).resolve().parent / "fixtures" / "seed.demo.json"

# The datasync sample Run's times, as stored: SQLite keeps UTC datetimes
# without their offset (monitor_tables.py). Its Missed deadline is the
# start plus the Job's placeholder 24h interval and 6h grace.
STARTED_UTC = datetime(2026, 11, 5, 12, 40, 33)
EXPECTED_BY = datetime(2026, 11, 6, 18, 40, 33)

# The broken (job, layer pair, Metric) triples the seeded Rules flag in
# the sample Runs (the seed's configuration spells out the same breaks in
# its own tests): the datasync Run's 12 failed Processes against the
# Job-wide errors ceiling, its six full-reload-sized imports against the
# Job-wide rows_inserted ceiling, and its three broken layer-pair floors;
# and in every partshoering pass, the TABLE_002 layer above the Job-wide
# ceiling and the TABLE_006 layer below its layer-pair floor.
DATASYNC_ANOMALIES = {
    ("datasync", layer, source, name)
    for layer, source, name in [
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
        ("SYNTHETIC.MILJOE_TEST.LAYER_022", "synthetic/miljoe_feature_022", "rows_inserted"),
        ("SYNTHETIC.TRAFIK_TEST.LAYER_031", "synthetic/trafik_feature_031", "rows_inserted"),
        ("SYNTHETIC.NATUR_TEST.LAYER_058", "synthetic/natur_feature_058", "rows_inserted"),
        ("SYNTHETIC.VEJ_TEST.LAYER_059", "synthetic/vej_feature_059", "rows_inserted"),
        ("SYNTHETIC.BYG_TEST.LAYER_085", "synthetic/byg_feature_085", "rows_inserted"),
        ("SYNTHETIC.VAND_TEST.LAYER_092", "synthetic/vand_feature_092", "rows_inserted"),
        ("SYNTHETIC.VAND_TEST.LAYER_004", "synthetic/vand_feature_004", "rows_inserted"),
        ("SYNTHETIC.PLAN_TEST.LAYER_097", "synthetic/plan_feature_097", "rows_inserted"),
        ("SYNTHETIC.DRIFT_TEST.LAYER_112", "synthetic/drift_feature_112", "rows_inserted"),
    ]
}
PARTSHOERING_ANOMALIES = {
    ("partshoering", pair[0], pair[1], "rows_inserted")
    for pair in [
        ("SYNTHETIC.PARTY_TEST.TABLE_002", "SYNTHETIC.SRC_TEST.VIEW_002"),
        ("SYNTHETIC.PARTY_TEST.TABLE_006", "SYNTHETIC.SRC_TEST.VIEW_006"),
    ]
}


@pytest.fixture()
def samples(tmp_path: Path) -> dict[str, Path]:
    """Throwaway copies of both sample Jobs' Evidence, for the Scan to read."""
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


@pytest.fixture()
def configured(engine: Engine, samples: dict[str, Path]):
    """A store whose config points at the sample Evidence (decision 0007: the
    Scan reads the store's sources, so they must be in it)."""
    seed.seed_config(engine, evidence_dirs=samples, seed_path=DEMO_SEED)


def _all(engine: Engine, table) -> list:
    with engine.connect() as conn:
        return conn.execute(select(table)).all()


def _evidence_files(samples: dict[str, Path]) -> list[Path]:
    """Both sample Jobs' Evidence files, as the Scan reads them."""
    return sorted(
        path
        for directory in samples.values()
        for path in directory.iterdir()
        if path.suffix.lower() in (".txt", ".csv", ".log")
    )


def _anomalies(engine: Engine) -> set[tuple[str, str, str, str]]:
    """The (job, layer pair, Metric) triples the store's Anomaly findings name."""
    tables = monitor_tables.tables()
    with engine.connect() as conn:
        rows = conn.execute(
            select(
                tables.finding.c.job_key,
                tables.process.c.output_layer,
                tables.process.c.source,
                tables.finding.c.name,
            )
            .select_from(
                tables.finding.join(
                    tables.process, tables.process.c.id == tables.finding.c.process_id
                )
            )
            .where(tables.finding.c.kind == "anomaly")
        ).all()
    return {(row.job_key, row.output_layer, row.source, row.name) for row in rows}


def test_the_scan_records_the_sample_runs_and_judges_them(configured, engine):
    """One pass over the store's own sources: the same Runs the seed
    records (its tests spell out the counts), each newly recorded Process
    judged against its Job's Rules — the seeded demonstrative limits flag
    21 datasync breaks and one per pass for the partshoering Job's two
    broken pairs — and, on a clock long past both Jobs' placeholder
    deadlines, one Missed finding each (decision 0007)."""
    result = run_scan(engine, now=datetime(2099, 3, 1))

    assert (result.runs, result.processes, result.metric_values) == (5, 148, 284)
    # 21 datasync breaks + the partshoering Job's 2 broken pairs in each
    # of its 4 passes.
    assert result.anomalies == 21 + 2 * 4
    assert result.missed == 2
    assert result.missed_resolved == 0
    assert _anomalies(engine) == DATASYNC_ANOMALIES | PARTSHOERING_ANOMALIES

    tables = monitor_tables.tables()
    # The skips the pass reports, never silently (decision 0007): the invented
    # Job with no parser, and the retired one.
    assert result.skipped == (
        "job 'fot-export': no parser configured",
        "job 'geodata-backup': inactive (retired) — not scanned, never Missed",
    )
    # The never-run invented Job has no anchor: no Missed finding for it.
    findings = _all(engine, tables.finding)
    missed = [finding for finding in findings if finding.kind == "missed"]
    assert {finding.job_key for finding in missed} == {"datasync", "partshoering"}
    for finding in missed:
        assert finding.detected_at == datetime(2099, 3, 1)
        assert finding.resolved_at is None  # still open
        assert finding.process_id is None  # a Missed has no Process
        assert finding.name is None and finding.value is None
    datasync_missed = next(f for f in missed if f.job_key == "datasync")
    assert f"expected by {EXPECTED_BY:%Y-%m-%d %H:%M}" in datasync_missed.detail
    # An Anomaly finding names its offender: the LAYER_097 Process broke
    # two Rules — 24 rows below its layer-pair floor of 100 (decision 0005),
    # 1 error above the Job-wide ceiling of 0.
    (rows,) = [
        finding.value
        for finding in findings
        if finding.kind == "anomaly" and finding.name == "rows_inserted"
        and finding.detail.endswith("floor 100")
    ]
    assert rows == 24


def test_a_re_scan_records_nothing_twice(configured, engine):
    """``uq_run_job_dedupe`` makes a repeated pass idempotent, and an open
    Missed finding is not duplicated while the Job stays overdue."""
    run_scan(engine, now=datetime(2099, 3, 1))
    tables = monitor_tables.tables()
    before = len(_all(engine, tables.finding))

    result = run_scan(engine, now=datetime(2099, 3, 2))

    assert (
        result.runs,
        result.processes,
        result.metric_values,
        result.anomalies,
        result.missed,
    ) == (0, 0, 0, 0, 0)
    assert len(_all(engine, tables.run)) == 5
    assert len(_all(engine, tables.finding)) == before
    # The open findings keep their first detection, not the newest pass.
    assert all(
        finding.detected_at == datetime(2099, 3, 1)
        for finding in _all(engine, tables.finding)
    )


def test_runs_recorded_another_way_are_not_re_judged(configured, engine, samples):
    """A Process is judged when the Scan records it (decision 0007): Runs the
    dev seed recorded carry no Anomaly findings from a later Scan."""
    seed.seed_runs(engine, evidence_dirs=samples, seed_path=DEMO_SEED)

    result = run_scan(engine, now=datetime(2099, 3, 1))

    assert (result.runs, result.processes, result.metric_values, result.anomalies) == (
        0,
        0,
        0,
        0,
    )
    # Missed still lands: the store's whole history judges the Job, not
    # just this pass's records.
    assert result.missed == 2
    assert _anomalies(engine) == set()


def test_a_missed_finding_resolves_when_the_job_runs_again(configured, engine):
    """The pass that finds an overdue Job back on schedule resolves its
    open finding; the still-overdue Job keeps its own (decision 0007)."""
    run_scan(engine, now=datetime(2099, 3, 1))
    tables = monitor_tables.tables()

    # The datasync Job runs again — fresh Evidence, one day before the
    # scan's clock, well inside its 24h + 6h window.
    with engine.begin() as conn:
        conn.execute(
            insert(tables.run).values(
                job_key="datasync",
                dedupe_id="2099-02-20T12:00:00",
                started_at=datetime(2099, 2, 20, 12, 0),
                ended_at=datetime(2099, 2, 20, 12, 30),
            )
        )

    result = run_scan(engine, now=datetime(2099, 2, 21, 12, 0))

    assert result.missed == 0
    assert result.missed_resolved == 1
    findings = _all(engine, tables.finding)
    (datasync,) = [f for f in findings if f.kind == "missed" and f.job_key == "datasync"]
    assert datasync.resolved_at == datetime(2099, 2, 21, 12, 0)
    (partshoering,) = [
        f for f in findings if f.kind == "missed" and f.job_key == "partshoering"
    ]
    assert partshoering.resolved_at is None  # still overdue, still open


def test_a_dry_run_records_nothing_and_deletes_nothing(configured, engine, samples):
    """``dry_run`` reports what the pass would commit, inside a
    transaction that rolls back: the store stays untouched and no
    Evidence goes (decision 0007)."""
    result = run_scan(engine, now=datetime(2099, 3, 1), dry_run=True)

    assert (result.runs, result.processes, result.metric_values) == (5, 148, 284)
    assert result.anomalies == 29
    assert result.missed == 2
    tables = monitor_tables.tables()
    assert not _all(engine, tables.run)
    assert not _all(engine, tables.finding)
    assert all(path.exists() for path in _evidence_files(samples))
    assert result.evidence_deleted == ()


def _flag_file_sources(engine: Engine, job_key: str, keep_days: int = 0) -> None:
    """Give every file Evidence source of the Job a retention policy that
    flags delete_after_parse, with the given keep_days window (decision 0006).
    The seeded placeholder policy is replaced, not duplicated."""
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


def test_the_scan_deletes_only_the_flagged_sources_aged_out_evidence(
    configured, engine, samples
):
    """Retention is the store's call and the Scan honors it like the seed
    does (decision 0006): a flagged source's files go once their Run has aged
    past the window — and only after the pass's facts are committed."""
    _flag_file_sources(engine, "datasync", keep_days=7)

    # Six days after the 2026 datasync Run: inside the window, kept.
    kept = run_scan(engine, now=datetime(2026, 11, 11))
    assert kept.evidence_deleted == ()
    assert all(path.exists() for path in _evidence_files(samples))

    # A month after: aged past the window. The partshoering Job carries
    # no policy — its Evidence stays, and so does NOTE.md, which is not
    # Evidence.
    aged = run_scan(engine, now=datetime(2026, 12, 5))
    assert aged.evidence_deleted == (
        samples["datasync"] / "DataSyncSyntetisk20261105_1340.txt",
        samples["datasync"] / "DataSyncSyntetisk20261105_1340.csv",
    )
    assert not any(path.exists() for path in aged.evidence_deleted)
    assert (samples["partshoering"] / "log_partshoering_2099-02-03.log").exists()
    assert (samples["datasync"] / "NOTE.md").exists()


def test_an_unknown_parser_is_skipped_and_the_scan_continues(configured, engine):
    """A Job naming a parser that is not built is skipped with a reason —
    the pass keeps going, and the Job is still judged for Missed."""
    tables = monitor_tables.tables()
    with engine.begin() as conn:
        conn.execute(
            update(tables.job)
            .where(tables.job.c.key == "partshoering")
            .values(parser="nonexistent")
        )

    result = run_scan(engine, now=datetime(2026, 11, 6, 12))

    # Only the datasync Job's Run; the clock is inside its window, so no
    # Missed finding. The re-pointed Job has no Runs: unanchored, not
    # Missed (GLOSSARY.md).
    assert result.runs == 1
    assert result.anomalies == 21
    assert result.missed == 0
    assert (
        "job 'partshoering': parser 'nonexistent' is not built" in result.skipped
    )


def test_an_unreadable_evidence_folder_is_skipped_and_the_scan_continues(
    configured, engine, tmp_path
):
    """An Evidence source pointing at a folder that is not there (an
    unreachable share, in production) is a reported skip, never a silent
    one and never a failed pass (decision 0007)."""
    tables = monitor_tables.tables()
    with engine.begin() as conn:
        conn.execute(
            insert(tables.evidence_source).values(
                job_key="partshoering",
                kind="file",
                location=str(tmp_path / "missing" / "log_partshoering*.log"),
                connection_url=None,
            )
        )

    result = run_scan(engine, now=datetime(2026, 11, 6, 12))

    assert result.runs == 5  # both Jobs' real folders still harvested
    assert any(
        note.startswith("job 'partshoering': Evidence folder") and
        "unreadable" in note
        for note in result.skipped
    )


def test_a_format_surprise_still_fails_loudly(configured, engine, samples):
    """The parsers' ValueError is not a skip: Evidence the samples do not
    document aborts the whole pass, and nothing is committed or deleted
    (decision 0007 — a scheduled Scan that guessed would record fiction)."""
    # A .txt/.csv pair whose log content is from no documented format:
    # a close for a layer block the Evidence never started.
    (samples["datasync"] / "DataSync20991231_2359.txt").write_text(
        "Start sync proces.\nImport slut SYNTHETIC.TEST.LAYER_999 antal:-1 tid:0:00\n",
        encoding="utf-8",
    )
    (samples["datasync"] / "DataSync20991231_2359.csv").write_text("", encoding="utf-8")
    _flag_file_sources(engine, "datasync")

    with pytest.raises(ValueError, match="ends a layer block"):
        run_scan(engine, now=datetime(2099, 3, 1))

    tables = monitor_tables.tables()
    assert not _all(engine, tables.run)  # the whole pass rolled back
    assert all(path.exists() for path in _evidence_files(samples))
