"""``evidence/datasync.py`` — extracting Run and Process facts from the session logs.

Built on the synthetic sample (``samples/datasync/``, documented in its
NOTE.md) and validated against the production Evidence (collected from
the Job's real log folder, kept out of this repository): these tests pin
the sample session's
envelope and its 120 Processes, and the production formats the parser
accounts for — sessions with several sections and retried layers, the
two eras of time prefixes, both failure shapes, and the snapshot and
empty logs the tool leaves behind. The tests stay on the synthetic
sample and small crafted logs: the production folder is live Evidence,
not a fixture.
"""

from datetime import datetime, timezone
from pathlib import Path

import pytest

from gis_driftmonitor.evidence import datasync

SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "datasync"
TXT = SAMPLES / "DataSyncSyntetisk20261105_1340.txt"
CSV = SAMPLES / "DataSyncSyntetisk20261105_1340.csv"

# The sample Run, as NOTE.md's candidate facts state it. 13:40:33 to
# 14:35:38 local time on 2026-11-05, which is CET (UTC+1).
STARTED_UTC = datetime(2026, 11, 5, 12, 40, 33, tzinfo=timezone.utc)
ENDED_UTC = datetime(2026, 11, 5, 13, 35, 38, tzinfo=timezone.utc)

# The Run's 120 Processes: 76 attempted (12 of them failed), 44 skipped.
ATTEMPTED, FAILED, SKIPPED = 76, 12, 44


def a_pair(directory: Path, stamp: str, txt: str) -> tuple[Path, Path]:
    """One Evidence pair written into ``directory``: its .txt and .csv."""
    txt_path = directory / f"DataSync{stamp}.txt"
    csv_path = directory / f"DataSync{stamp}.csv"
    txt_path.write_text(txt, encoding="utf-8")
    csv_path.write_text("GISFeature;FOTFeature;Interval;AntalFEJL;Nye/Opdateret\n", encoding="utf-8")
    return txt_path, csv_path


def test_parse_session_extracts_the_sampled_envelope_and_processes():
    facts = datasync.parse_session(TXT)

    assert facts.dedupe_id == "2026-11-05T13:40:33"
    assert facts.started_at == STARTED_UTC
    assert facts.ended_at == ENDED_UTC

    statuses = [process.process_status for process in facts.processes]
    assert len(statuses) == ATTEMPTED + SKIPPED
    assert statuses.count("success") == ATTEMPTED - FAILED
    assert statuses.count("failed") == FAILED
    assert statuses.count("skipped") == SKIPPED


def test_parse_session_extracts_per_process_facts():
    facts = datasync.parse_session(TXT)

    first = facts.processes[0]
    assert (first.output_layer, first.source) == (
        "SYNTHETIC.PLAN_TEST.LAYER_001",
        "synthetic/plan_feature_001",
    )
    assert first.process_status == "success"
    assert first.metrics == {
        "rows_inserted": 13815,
        "errors": 0,
        # 53 seconds: 0.883 minutes, rounded half away from zero to 1.
        "duration_min": 1,
    }

    # The one failed layer that partially imported still shows its rows
    # (NOTE.md): antal 24, not the -1 of a full failure. The Errors
    # Metric is the block's own FEJL line count — the sample CSV's
    # AntalFEJL is no longer Evidence for facts.
    partial = next(
        process
        for process in facts.processes
        if process.output_layer == "SYNTHETIC.PLAN_TEST.LAYER_097"
    )
    assert partial.process_status == "failed"
    assert partial.metrics["rows_inserted"] == 24
    assert partial.metrics["errors"] == 1

    # A skipped Process is its recorded skip: no Metrics at all, absent
    # rather than zero.
    skipped = next(
        process
        for process in facts.processes
        if process.output_layer == "SYNTHETIC.NATUR_TEST.LAYER_002"
    )
    assert skipped.process_status == "skipped"
    assert skipped.metrics == {}

    # The Errors Metric is the log's own statement: one FEJL line per
    # failed block.
    assert (
        sum(process.metrics.get("errors", 0) for process in facts.processes) == FAILED
    )


def test_runs_reads_the_sample_session_with_its_files():
    (facts, paths), *rest = datasync.runs(SAMPLES)

    assert not rest
    assert (facts.dedupe_id, facts.started_at, facts.ended_at) == (
        "2026-11-05T13:40:33",
        STARTED_UTC,
        ENDED_UTC,
    )
    assert paths == (TXT, CSV)


def test_runs_skips_dead_starts_and_snapshot_files(tmp_path):
    """The tool's own two non-Records: a 0-byte log and a prefix snapshot.

    A session that crashed before logging anything leaves an empty log
    — no Run can be read from it — and the tool rewrites its growing
    session log under a new minute-stamped name, so one session leaves
    several files whose content grows by prefix. Only the maximal file
    is the session's record.
    """
    a_pair(tmp_path, "20260513_0920", "Start sync proces.\nLAYER.A first line\n")
    maximal, csv = a_pair(
        tmp_path, "20260513_0927", "Start sync proces.\nLAYER.A first line\nand more\n"
    )
    a_pair(tmp_path, "20260513_0930", "")

    runs = list(datasync.runs(tmp_path))

    assert len(runs) == 1
    assert runs[0][1] == (maximal, csv)


def test_the_final_attempt_tells_the_layer_story(tmp_path):
    """A layer retried in a later section is recorded once, by its last attempt.

    The production sessions retry a failed layer in a new section, and
    the tool's own CSV shows the final state — the parser agrees.
    """
    txt, _csv = a_pair(
        tmp_path,
        "20260601_1009",
        "\n".join(
            [
                "10:00:00 Start sync proces.",
                "10:00:00 Start sync LAYER.A",
                "10:00:00 Sync LAYER.A til source/a - totaludskiftning",
                "10:00:01 FEJL OPSTÅET ved Check resultat fra datahentning.",
                "10:00:01 Import slut source/a antal:-1 tidsforbrug: 00:01",
                "10:00:01 Slut synkronisering",
                "10:05:00 Start sync proces.",
                "10:05:00 Start sync LAYER.A",
                "10:05:00 Sync LAYER.A til source/a - totaludskiftning",
                "10:05:02 Import slut source/a antal:100 tid:00:02",
                "10:05:02 Slut synkronisering",
            ]
        )
        + "\n",
    )

    facts = datasync.parse_session(txt)

    assert facts.dedupe_id == "2026-06-01T10:00:00"
    assert facts.started_at == datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc)  # CEST
    assert facts.ended_at == datetime(2026, 6, 1, 8, 5, 2, tzinfo=timezone.utc)
    (attempt,) = facts.processes
    assert (attempt.output_layer, attempt.source, attempt.process_status) == (
        "LAYER.A",
        "source/a",
        "success",
    )
    assert attempt.metrics == {"rows_inserted": 100, "duration_min": 0, "errors": 0}


def test_a_block_abandoned_on_a_failure_is_failed_without_rows(tmp_path):
    """'FEJL ved sync': the block is abandoned — no close, so no rows or duration.

    The Errors Metric is the block's FEJL line; the rows the Evidence
    never stated are absent, not zero.
    """
    txt, _csv = a_pair(
        tmp_path,
        "20261015_0824",
        "\n".join(
            [
                "08:24:47 Start sync proces.",
                "08:24:47 Start sync LAYER.B",
                "08:24:47 Starter import af WFS 'source/b'",
                "08:24:48 FEJL ved sync (Get bbox) FEJL i DeleteAll Cannot acquire a lock.",
                "08:24:48 Slut synkronisering",
            ]
        )
        + "\n",
    )

    facts = datasync.parse_session(txt)

    (process,) = facts.processes
    assert (process.output_layer, process.source, process.process_status) == (
        "LAYER.B",
        "source/b",
        "failed",
    )
    assert process.metrics == {"errors": 1}


def test_a_block_abandoned_without_a_failure_is_unknown(tmp_path):
    """A block the log leaves without outcome and without a close is 'unknown'."""
    txt, _csv = a_pair(
        tmp_path,
        "20260601_1411",
        "\n".join(
            [
                "10:00:00 Start sync proces.",
                "10:00:00 Start sync LAYER.C",
                "10:00:00 Sync LAYER.C til source/c - totaludskiftning",
                "10:00:01 Slut synkronisering",
            ]
        )
        + "\n",
    )

    facts = datasync.parse_session(txt)

    (process,) = facts.processes
    assert (process.output_layer, process.source, process.process_status) == (
        "LAYER.C",
        "source/c",
        "unknown",
    )
    assert process.metrics == {}


def test_the_era_without_prefixes_anchors_on_gemmer_dato_and_the_stamp(tmp_path):
    """Until July 2026 the logs carry no time prefixes at all.

    The Run's Start is the first 'Gemmer dato' fetch moment — the only
    dated anchor — and its End the file name's stamp, the moment the
    tool finalized the log.
    """
    txt, _csv = a_pair(
        tmp_path,
        "20260603_0836",
        "\n".join(
            [
                "License: OK",
                "Start sync proces.",
                "Start sync LAYER.D",
                "Sync LAYER.D til source/d - totaludskiftning",
                "Starter import af WFS 'source/d'",
                "Gemmer dato 03-06-2026 08:35:42",
                "Import slut source/d antal:50 tidsforbrug: 00:02",
                "Slut synkronisering",
            ]
        )
        + "\n",
    )

    facts = datasync.parse_session(txt)

    assert facts.dedupe_id == "2026-06-03T08:35:42"
    assert facts.started_at == datetime(2026, 6, 3, 6, 35, 42, tzinfo=timezone.utc)
    assert facts.ended_at == datetime(2026, 6, 3, 6, 36, tzinfo=timezone.utc)
    (process,) = facts.processes
    assert process.metrics["rows_inserted"] == 50


def test_the_real_koerer_ike_line_with_its_trailing_reason(tmp_path):
    """The production skip lines carry a trailing interval reason the
    samples do not show — the pair is matched by the prefix alone."""
    txt, _csv = a_pair(
        tmp_path,
        "20260512_2121",
        "\n".join(
            [
                "Start sync proces.",
                "Kører ikke [source/e] -> [LAYER.E] pga intervallet er ikke opfyldt 7",
                "Slut synkronisering",
            ]
        )
        + "\n",
    )

    facts = datasync.parse_session(txt)

    (process,) = facts.processes
    assert (process.output_layer, process.source, process.process_status) == (
        "LAYER.E",
        "source/e",
        "skipped",
    )
    assert process.metrics == {}


def test_a_failed_block_with_no_source_is_recorded_half_known(tmp_path):
    """A failure can arrive before the block states its pair.

    One production session had a layer die on a HttpClient timeout
    before any line named its source: the layer from 'Start sync' is a
    fact, the attempt failed with its errors, and only the source is
    unknown — recorded as absent, never guessed, and never a format
    surprise (it is real Evidence).
    """
    txt, _csv = a_pair(
        tmp_path,
        "20261113_2148",
        "\n".join(
            [
                "21:34:00 Start sync proces.",
                "21:35:09 Start sync SYNTHETIC.VAND_TEST.LAYER_121",
                "21:35:09 Åbner data 'SYNTHETIC.VAND_TEST.LAYER_121'",
                "21:35:09 Hent attributter fra Jupiter ()",
                "21:36:49 FEJL ved sync (Get bbox) The request was"
                " canceled due to the configured HttpClient.Timeout of"
                " 100 seconds elapsing.",
                "21:36:49 Kører ikke [synthetic/natur_feature_122] ->"
                " [SYNTHETIC.NATUR_TEST.LAYER_122] pga intervallet"
                " ikke opfyldt 7",
                "21:36:49 Sidste opdatering var 4 dage siden: 09-11-2026 21:05:19",
                "21:36:49 Slut synkronisering",
            ]
        )
        + "\n",
    )

    facts = datasync.parse_session(txt)

    first, second = facts.processes
    assert (first.output_layer, first.source, first.process_status) == (
        "SYNTHETIC.VAND_TEST.LAYER_121",
        "",
        "failed",
    )
    assert first.metrics == {"errors": 1}
    assert (second.output_layer, second.process_status) == (
        "SYNTHETIC.NATUR_TEST.LAYER_122",
        "skipped",
    )


def test_file_pairs_pairs_the_samples_and_skips_the_note():
    pairs = datasync.file_pairs(SAMPLES)

    assert len(pairs) == 1
    txt, csv = pairs[0]
    assert (txt.name, csv.name) == (TXT.name, CSV.name)
