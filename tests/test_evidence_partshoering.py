"""``evidence/partshoering.py`` — extracting Run and Process facts from the sample logs.

The extraction is built on the collected samples
(``samples/partshoering/``, documented in its NOTE.md): these tests pin
the four sample Runs — one pass over the Job's 7 layers each, two of
them sharing one file — the Process Status rule NOTE.md still calls a
candidate, and the loud failure on anything the samples do not
document. The samples are synthetic or scrubbed (February 2099 dates)
and unvalidated, so a format surprise must never pass silently.
"""

import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from gis_driftmonitor.evidence import partshoering

SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "partshoering"
FIRST_LOG = SAMPLES / "log_partshoering_2099-02-01.log"
TWO_RUN_LOG = SAMPLES / "log_partshoering_2099-02-03.log"

# The first sample Run's times: started 2099-02-01 05:56:09 local time,
# ended 05:59:08. February is CET (UTC+1).
STARTED_UTC = datetime(2099, 2, 1, 4, 56, 9, tzinfo=timezone.utc)
ENDED_UTC = datetime(2099, 2, 1, 4, 59, 8, tzinfo=timezone.utc)

# One Run is one pass over the Job's layers (NOTE.md): 7 per pass, four
# passes across the three sample files.
LAYERS_PER_RUN = 7
DEDUPE_IDS = [
    "2099-02-01T05:56:09",
    "2099-02-02T05:56:22",
    "2099-02-03T05:56:17",
    "2099-02-03T13:52:46",
]


def copied_samples(tmp_path: Path) -> Path:
    """A throwaway copy of the samples, free to edit."""
    copies = tmp_path / "samples"
    shutil.copytree(SAMPLES, copies)
    return copies


def rewritten(path: Path, keep) -> Path:
    """Rewrite a copied log, keeping only the lines ``keep`` accepts."""
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(line for line in lines if keep(line)), encoding="utf-8")
    return path


def test_log_files_finds_the_days_and_skips_the_note():
    files = partshoering.log_files(SAMPLES)

    assert [path.name for path in files] == [
        "log_partshoering_2099-02-01.log",
        "log_partshoering_2099-02-02.log",
        "log_partshoering_2099-02-03.log",
    ]


def test_runs_finds_all_four_sample_runs():
    runs = list(partshoering.runs(SAMPLES))

    assert [facts.dedupe_id for facts, _paths in runs] == DEDUPE_IDS
    assert all(len(facts.processes) == LAYERS_PER_RUN for facts, _paths in runs)
    assert all(
        process.process_status == "success"
        for facts, _paths in runs
        for process in facts.processes
    )
    # Each Run comes with the log file that documents it.
    assert [path.name for _facts, (path,) in runs] == [
        FIRST_LOG.name,
        "log_partshoering_2099-02-02.log",
        TWO_RUN_LOG.name,
        TWO_RUN_LOG.name,
    ]


def test_parse_file_extracts_the_run_envelope():
    (run,) = partshoering.parse_file(FIRST_LOG)

    assert run.dedupe_id == DEDUPE_IDS[0]
    assert (run.started_at, run.ended_at) == (STARTED_UTC, ENDED_UTC)
    assert len(run.processes) == LAYERS_PER_RUN


def test_parse_file_extracts_per_process_facts():
    (run,) = partshoering.parse_file(FIRST_LOG)

    first = run.processes[0]
    assert (first.output_layer, first.source) == (
        "SYNTHETIC.PARTY_TEST.TABLE_001",
        "SYNTHETIC.SRC_TEST.VIEW_001",
    )
    # 05:56:09.829 to 05:57:19.531 is 69.702 seconds — 1.16 minutes,
    # rounded half away from zero to 1.
    assert first.metrics == {"rows_inserted": 123840, "duration_min": 1}

    # Metric values are integers (GLOSSARY.md): durations round to whole
    # minutes, so the 9.5-second TABLE_007 layer records 0.
    last = run.processes[-1]
    assert (last.output_layer, last.source) == (
        "SYNTHETIC.PARTY_TEST.TABLE_007",
        "SYNTHETIC.SRC_TEST.VIEW_007",
    )
    assert last.metrics == {"rows_inserted": 302, "duration_min": 0}


def test_parse_file_splits_a_days_two_runs():
    # No envelope line marks a Run's boundaries (NOTE.md): the second
    # pass starts when the first layer pair appears again.
    first, second = partshoering.parse_file(TWO_RUN_LOG)

    assert first.dedupe_id == "2099-02-03T05:56:17"
    assert (first.started_at, first.ended_at) == (
        datetime(2099, 2, 3, 4, 56, 17, tzinfo=timezone.utc),
        datetime(2099, 2, 3, 4, 58, 52, tzinfo=timezone.utc),
    )
    assert second.dedupe_id == "2099-02-03T13:52:46"
    assert (second.started_at, second.ended_at) == (
        datetime(2099, 2, 3, 12, 52, 46, tzinfo=timezone.utc),
        datetime(2099, 2, 3, 12, 55, 18, tzinfo=timezone.utc),
    )

    # Each pass runs the same layers in the same order (NOTE.md).
    assert [(p.output_layer, p.source) for p in first.processes] == [
        (p.output_layer, p.source) for p in second.processes
    ]


def test_parse_file_records_a_failed_layer_from_its_error_report(tmp_path):
    """A failed layer (the production answer to NOTE.md's open question).

    The block reports its tool error and closes with a 'Sluttid' — but
    no 'Opdatering gennemført.': the empty-and-refill never completed,
    so the fetched count is not rows inserted (absent, not zero), and
    the Process records one error and its duration.
    """
    samples = copied_samples(tmp_path)
    log = samples / FIRST_LOG.name
    lines = log.read_text(encoding="utf-8").splitlines()
    # Turn the first block into the production failure shape: keep its
    # 'rækker hentet' line, replace its success marker with the tool's
    # error report plus its unprefixed continuation lines.
    done = next(i for i, line in enumerate(lines) if line.endswith("Opdatering gennemført."))
    lines[done:done] = [
        "2099-02-01 05:57:18,000 | ERROR    | ‼️ Fejl under opdatering: Failed to execute.",
        "ERROR 000187: Only supports Geodatabase tables and feature classes",
        "Failed to execute (TruncateTable).",
        "",
    ]
    del lines[done + 4]
    log.write_text("\n".join(lines), encoding="utf-8")

    (run,) = partshoering.parse_file(log)

    (failed, *rest) = run.processes
    assert all(process.process_status == "success" for process in rest)
    assert failed.process_status == "failed"
    # The block fetched 123,840 rows but inserted none of them: the
    # fetched count is not rows inserted on a failure.
    assert "rows_inserted" not in failed.metrics
    assert failed.metrics["errors"] == 1
    assert failed.metrics["duration_min"] == 1  # 05:56:09 to 05:57:18: 1.15 minutes


def test_parse_file_records_a_crashed_pass_as_unknown_with_no_end(tmp_path):
    """A log that ends mid-block: the pass crashed.

    The dangling block shows a start but no outcome — Process Status
    'unknown', no Metrics — and the Run it belonged to records no End:
    what happened after is nothing the Evidence shows.
    """
    samples = copied_samples(tmp_path)
    log = samples / FIRST_LOG.name
    lines = log.read_text(encoding="utf-8").splitlines()
    # Cut the log just after the first block's rows line: the block
    # dangles to the end of the file, exactly the week of crashed passes
    # the production Evidence documents.
    cut = next(i for i, line in enumerate(lines) if "123840 rækker hentet" in line)
    log.write_text("\n".join(lines[: cut + 1]) + "\n", encoding="utf-8")

    (run,) = partshoering.parse_file(log)

    (unknown,) = run.processes
    assert unknown.process_status == "unknown"
    assert unknown.metrics == {}
    assert run.ended_at is None


def test_parse_file_reads_the_older_grammar(tmp_path):
    """Until mid-October 2025 the blocks opened unnamed: '=== Starter
    dataflytning ===' with the pair stated in a '→ Fra:' line inside —
    and the tool wrote the opening line twice."""
    log = tmp_path / "log_partshoering_2025-10-15.log"
    log.write_text(
        "\n".join(
            [
                "2025-10-15 14:07:21,187 | INFO     | === Starter dataflytning ===",
                "2025-10-15 14:07:21,187 | INFO     | === Starter dataflytning ===",
                "2025-10-15 14:07:21,187 | INFO     | → Fra: SYNTHETIC.SRC_TEST.VIEW_002 --> SYNTHETIC.PARTY_TEST.TABLE_002",
                "2025-10-15 14:07:33,681 | INFO     | → 17004 rækker hentet.",
                "2025-10-15 14:07:44,051 | INFO     | → Opdatering gennemført.",
                "2025-10-15 14:07:44,132 | INFO     | Sluttid: 2025-10-15 14:07:44",
                "2025-10-15 14:07:44,156 | INFO     | --------------------------------------------------",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    (run,) = partshoering.parse_file(log)

    assert run.dedupe_id == "2025-10-15T14:07:21"
    (process,) = run.processes
    assert (process.output_layer, process.source) == (
        "SYNTHETIC.PARTY_TEST.TABLE_002",
        "SYNTHETIC.SRC_TEST.VIEW_002",
    )
    assert process.metrics == {"rows_inserted": 17004, "duration_min": 0}


def test_parse_file_reads_the_rewritten_days_own_envelope(tmp_path):
    """One rewritten day (2026-10-15) gave the Runs their own envelope —
    and its deployment failures are Runs that died before touching any
    layer: an envelope, no Processes, no End."""
    log = tmp_path / "log_partshoering_2026-10-15.log"
    log.write_text(
        "\n".join(
            [
                "2026-10-15 11:38:02,129 | INFO     | START proces=partshoering run_id=6804475a",
                "2026-10-15 11:38:02,145 | ERROR    | Den samlede kørsel fejlede",
                "Traceback (most recent call last):",
                '  File "c:\\scripts\\partshoering\\partshoering.py", line 96, in main',
                "ModuleNotFoundError: No module named 'arcpy'",
                "2026-10-15 11:40:06,711 | INFO     | START proces=partshoering run_id=aaf355ec",
                "2026-10-15 11:40:06,726 | INFO     | Starter: SYNTHETIC.SRC_TEST.VIEW_001 --> SYNTHETIC.PARTY_TEST.TABLE_001",
                "2026-10-15 11:40:07,000 | INFO     | Kopierer data fra view til midlertidig feature class...",
                "2026-10-15 11:40:08,000 | INFO     | SYNTHETIC.SRC_TEST.VIEW_001: 124265 rækker hentet",
                "2026-10-15 11:40:09,000 | INFO     | Opdatering gennemført: SYNTHETIC.PARTY_TEST.TABLE_001",
                "2026-10-15 11:40:10,000 | INFO     | Sluttid for SYNTHETIC.SRC_TEST.VIEW_001: 2026-10-15 11:40:10.000000",
                "2026-10-15 11:40:11,000 | INFO     | SLUT proces=partshoering run_id=aaf355ec",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    first, second = partshoering.parse_file(log)

    # The deployment failure: a Run that started and died — its own
    # envelope, no Processes, no End.
    assert first.dedupe_id == "2026-10-15T11:38:02"
    assert (first.started_at, first.ended_at) == (
        datetime(2026, 10, 15, 9, 38, 2, tzinfo=timezone.utc),
        None,
    )
    assert first.processes == []
    # The next Run — a good pass in the rewritten day's own block
    # grammar, its envelope opening the Run where the pair-repeat rule
    # opens them in every other grammar.
    assert second.dedupe_id == "2026-10-15T11:40:06"
    (process,) = second.processes
    assert (process.output_layer, process.source, process.process_status) == (
        "SYNTHETIC.PARTY_TEST.TABLE_001",
        "SYNTHETIC.SRC_TEST.VIEW_001",
        "success",
    )
    assert process.metrics == {"rows_inserted": 124265, "duration_min": 0}


def test_parse_file_fails_loudly_on_an_undocumented_log_level(tmp_path):
    samples = copied_samples(tmp_path)
    log = samples / FIRST_LOG.name
    log.write_text(
        log.read_text(encoding="utf-8").replace(" | INFO     | ", " | WARNING  | ", 1),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="log level WARNING"):
        partshoering.parse_file(log)


def test_parse_file_fails_loudly_when_a_block_states_no_row_count(tmp_path):
    samples = copied_samples(tmp_path)
    log = rewritten(
        samples / FIRST_LOG.name,
        lambda line: "123840 rækker hentet" not in line,
    )

    with pytest.raises(ValueError, match="success without its 'rækker hentet' count"):
        partshoering.parse_file(log)


def test_parse_file_fails_loudly_on_a_line_the_samples_do_not_document(tmp_path):
    samples = copied_samples(tmp_path)
    log = samples / FIRST_LOG.name
    lines = log.read_text(encoding="utf-8").splitlines()
    lines.insert(1, "this is not a log line")
    log.write_text("\n".join(lines), encoding="utf-8")

    with pytest.raises(ValueError, match="not a log line"):
        partshoering.parse_file(log)


def test_parse_file_fails_loudly_when_a_sluttid_has_no_starter(tmp_path):
    samples = copied_samples(tmp_path)
    log = samples / FIRST_LOG.name
    lines = log.read_text(encoding="utf-8").splitlines()
    # Between the first two blocks, where only noise belongs.
    lines.insert(10, "2099-02-01 05:57:20,000 | INFO     | Sluttid: 2099-02-01 05:57:20")
    log.write_text("\n".join(lines), encoding="utf-8")

    with pytest.raises(ValueError, match="never started"):
        partshoering.parse_file(log)
