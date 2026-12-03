"""Extract Run and Process facts from the datasync Job's Evidence: one session log per Run.

Built on the collected samples (``samples/datasync/NOTE.md``) and
validated against the production Evidence (collected from the Job's
real log folder and kept out of this repository — every one of its
sessions parses). The DataSync tool
writes one log per launch — one
*session* — so one session is one Run, and each layer it attempts or
skips is one Process (decision 0003).

The tool's own habits the parser accounts for, all observed in the
production Evidence:

* **Snapshot files.** The tool rewrites its session log under a new
  minute-stamped name as it progresses, so a session leaves several
  files whose content grows by prefix. Only the maximal file of a chain
  is the session's record; the prefix snapshots are the same Run and are
  skipped (``runs``).
* **Dead starts.** A session that crashes before logging anything
  leaves a 0-byte log. It records no start, so no Run can be read from
  it; ``runs`` skips it.
* **Two eras.** The older logs carry no time prefixes at all; the newer
  ones prefix every line with ``HH:MM:SS``. In the prefix-less era
  the only wall-clock anchor is each successful layer's ``Gemmer dato``
  line (the data-fetch moment, dated), and the file name's stamp is the
  moment the file was finalized — the session's end, minute precision.
  The Run's Start is the first anchor, its End the stamp: approximations,
  documented here, and the only ones the Evidence offers. In the prefixed
  era the envelope lines state Start and End exactly.
* **Sections.** A session consists of one or more ``Start sync
  proces.`` … ``Slut synkronisering`` sections — a scheduled pass is one
  section over every layer; a manual selection is one section per layer,
  and a failed layer is often retried in a later section.
* **The final attempt tells the story.** A layer attempted several
  times in one session is recorded once, by its last attempt — the tool's
  own CSV agrees (it shows the final state).
* **Failures.** Two shapes: ``FEJL OPSTÅET`` inside a block that then
  closes with ``Import slut`` (``antal:-1`` on a total failure, a real
  count on a partial import), and ``FEJL ved sync`` where the block is
  abandoned with no ``Import slut`` at all. Both are Process Status
  'failed'; a block abandoned with no failure line shown is 'unknown'.
  A ``FEJL ved sync`` can also arrive before the block states its pair
  — one production session had a layer die on a HttpClient timeout
  before any line named its source: the Process is
  recorded for its layer from ``Start sync`` alone, its source absent
  (empty), a half-known failure being a fact, not a format surprise.
  The Errors Metric is the block's count of ``FEJL`` lines — the
  production CSVs are stale last-success snapshots that are never
  updated on failure (verified), so the log is the only source of truth
  and the CSV is not Evidence for facts. (The synthetic samples' CSV
  carried a per-layer error count the logs do not; it is no longer read.)

Timestamps are ``Europe/Copenhagen`` local time and are returned as UTC.
"""

import re
from collections.abc import Iterator
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import NamedTuple
from zoneinfo import ZoneInfo

# The spec's time zone: Evidence timestamps are Danish local time, and
# the tzdata package supplies it on Windows.
LOCAL_TZ = ZoneInfo("Europe/Copenhagen")

# The Run's name timestamp, e.g. '20260512_2121' from
# 'DataSync20260512_2121.txt' — the moment the tool finalized the file.
_NAME_STAMP = re.compile(r"\d{8}_\d{4}")

# An optional 'HH:MM:SS ' prefix: absent from the logs' older era,
# present on every line in the newer one. The prefix carries no date;
# the file name's stamp gives the session its date.
_PREFIX = r"(?:(\d\d):(\d\d):(\d\d))? ?"

_RUN_START = re.compile(rf"^{_PREFIX}Start sync proces\.$")
_RUN_END = re.compile(rf"^{_PREFIX}Slut synkronisering$")
# One attempted layer: 'Start sync <GIS feature>' opens the block, the
# GIS feature being the Output layer (NOTE.md). 'Start sync proces.' —
# the envelope — is matched first.
_LAYER_START = re.compile(rf"^{_PREFIX}Start sync (\S+)$")
# The block's close: both spellings the tool has used — 'tidsforbrug: '
# (the samples and the older era) and 'tid:' (the newer era). 'antal'
# is -1 on a total failure, the real count on a partial
# import (NOTE.md).
_LAYER_END = re.compile(
    rf"^{_PREFIX}Import slut (\S+) antal:(-?\d+) (?:tidsforbrug: ?|tid:)(\d+):(\d\d)$"
)
# One skipped layer: 'Kører ikke [<FOT feature>] -> [<GIS feature>] pga
# intervallet ...' (NOTE.md). The real lines carry a trailing interval
# reason, matched by the prefix alone.
_LAYER_WAIT = re.compile(rf"^{_PREFIX}Kører ikke \[(\S+)\] -> \[(\S+)\]")
# The layer's data-fetch moment, dated: 'Gemmer dato 03-06-2026 08:36:47'.
# The only wall-clock anchor of the era without prefixes.
_SAVED_AT = re.compile(rf"^{_PREFIX}Gemmer dato (\d\d)-(\d\d)-(\d{{4}}) (\d\d):(\d\d):(\d\d)$")
# 'Sync <GIS feature> til <FOT feature> - ...': the pair mapping, stated
# once per block before the import starts.
_SYNC_TIL = re.compile(rf"^{_PREFIX}Sync (\S+) til\s+(\S+)")
# "Starter import af <provider> '<FOT feature>'": the import's source.
_IMPORT_OF = re.compile(rf"^{_PREFIX}Starter import af \S+ '(\S+)'")
# The failure markers: 'FEJL OPSTÅET ...' inside a block, and
# 'FEJL ved sync (...)'. Any line carrying FEJL inside a block marks
# the attempt failed and counts one error.
_FEJL = "FEJL"


class ProcessFacts(NamedTuple):
    """What one Process's Evidence says, in the monitor's vocabulary (GLOSSARY.md)."""

    # The layer pair the Process worked on: the Source synced into the
    # Output layer.
    output_layer: str
    source: str
    # One of the Process Statuses: success, failed, skipped, unknown.
    # 'unknown' is a block the Evidence leaves without an outcome —
    # abandoned with no failure line and no close.
    process_status: str
    # The Process's Metrics, by name — integers (GLOSSARY.md): counts, 0/1
    # flags, and durations in whole minutes. A Metric the Evidence does
    # not contain — all of them, for a skipped or abandoned Process — is
    # absent, not zero.
    metrics: dict[str, int]


class RunFacts(NamedTuple):
    """What one Run's Evidence says, in the monitor's vocabulary (GLOSSARY.md)."""

    # The Run's deterministic identity: its first evidenced moment, in
    # canonical local form — stable across the session's snapshots, so
    # re-seeding while a session grows cannot record it twice.
    dedupe_id: str
    # UTC.
    started_at: datetime
    # UTC; None when the Evidence shows no end of the Run.
    ended_at: datetime | None
    # One Process per layer the session touched, in first appearance
    # order; a layer attempted several times appears once, by its final
    # attempt.
    processes: list[ProcessFacts]


class _Attempt:
    """One layer block as the log's lines state it, mutable while open."""

    def __init__(self, output_layer: str) -> None:
        self.output_layer = output_layer
        self.source: str | None = None  # filled by the block's own lines
        self.errors = 0  # FEJL lines seen inside the block
        self.antal: int | None = None  # the close's antal; None until closed
        self.duration_min: int | None = None  # the close's whole minutes


def file_pairs(directory: Path | str) -> list[tuple[Path, Path]]:
    """A directory's .txt + .csv Evidence pairs, one per session (NOTE.md).

    Files are paired by their shared name timestamp; files without one
    (``NOTE.md``, ``DataSyncLogTotalArc.txt``, for instance) are not
    Evidence and are skipped. Raises ValueError when Evidence is
    ambiguous or a pair is incomplete.
    """
    directory = Path(directory)
    by_stamp: dict[str, dict[str, Path]] = {}
    for path in sorted(directory.iterdir()):
        if not path.is_file() or path.suffix.lower() not in (".txt", ".csv"):
            continue
        stamp = _NAME_STAMP.search(path.stem)
        if stamp is None:
            continue
        pair = by_stamp.setdefault(stamp.group(0), {})
        suffix = path.suffix.lower()
        if suffix in pair:
            raise ValueError(
                f"Two {suffix} Evidence files share the name timestamp"
                f" {stamp.group(0)}: cannot pair Runs."
            )
        pair[suffix] = path

    pairs = []
    for stamp, pair in sorted(by_stamp.items()):
        missing = [suffix for suffix in (".txt", ".csv") if suffix not in pair]
        if missing:
            raise ValueError(
                f"Evidence for Run {stamp} is missing its {', '.join(missing)} file."
            )
        pairs.append((pair[".txt"], pair[".csv"]))
    return pairs


def runs(directory: Path | str) -> Iterator[tuple[RunFacts, tuple[Path, ...]]]:
    """Every Run the directory's Evidence documents, each with its files.

    Reads one session per maximal log: a 0-byte log is a session that
    never logged anything (no Run can be read from it), and a log whose
    content is a prefix of another's is a snapshot of that same session
    — both are skipped, never parsed and never recorded.
    """
    pairs = file_pairs(directory)
    texts = {txt: txt.read_bytes() for txt, _csv in pairs}
    snapshots = {
        txt
        for txt, text in texts.items()
        if any(
            other is not txt and len(other_text) > len(text) and other_text.startswith(text)
            for other, other_text in texts.items()
        )
    }
    for txt, csv in pairs:
        if not texts[txt]:
            continue  # a dead start: nothing was ever logged
        if txt in snapshots:
            continue  # a prefix snapshot: the maximal log holds the session
        yield parse_session(txt), (txt, csv)


def parse_session(txt_path: Path | str) -> RunFacts:
    """Extract one session's Run envelope and its Processes from its log.

    The Run's identity is its first evidenced moment: the first
    envelope line's time when the log carries prefixes, else the first
    layer's ``Gemmer dato`` fetch moment, else the file name's stamp
    (the only thing a log with no timestamps at all still says). Its
    End is the last envelope line's time when present, else the file
    name's stamp — the moment the tool finalized the log, which in the
    prefix-less era is the only end the Evidence shows.

    Raises ValueError when a close arrives for a layer block the
    Evidence never started. A failed block that never stated its source
    is a fact, not a surprise: the Process is recorded for its layer
    from ``Start sync`` alone, its source absent, never guessed.
    """
    txt_path = Path(txt_path)
    stamp = _name_stamp(txt_path)
    run_date = _run_date(stamp)

    starts: list[datetime] = []  # the envelope lines' times (prefixed era)
    ends: list[datetime] = []
    saved: list[datetime] = []  # the layers' 'Gemmer dato' fetch moments
    # The session's story per layer, in first appearance order: each
    # layer's final attempt or its skip. An attempt always stands — a
    # later skip only says the layer was just synced, never that the
    # sync did not happen.
    layers: dict[str, ProcessFacts] = {}

    block: _Attempt | None = None

    def record(attempt: _Attempt) -> None:
        """Record the block as its layer's latest attempt."""
        layers[attempt.output_layer] = _process(attempt)

    def abandon() -> None:
        """Close the open block, abandoned: no ``Import slut`` came."""
        nonlocal block
        if block is None:
            return
        if block.source is not None or block.errors:
            # A failed block records what it states, source or not: the
            # production Evidence holds a session whose layer died on a
            # HttpClient timeout before any line named its pair. The
            # layer from 'Start sync' is a fact, and the
            # attempt failed with its errors; only the source is
            # unknown, recorded as absent (empty), never guessed.
            record(block)
        # A block abandoned before stating anything but its layer, with
        # no failure shown: the Evidence says nothing pairable about it,
        # and nothing is recorded — the log's next lines say what the
        # session did next.
        block = None

    for line in txt_path.read_text(encoding="utf-8").splitlines():
        if match := _RUN_START.match(line):
            abandon()
            if (moment := _prefixed(match, run_date)) is not None:
                starts.append(moment)
        elif match := _RUN_END.match(line):
            abandon()
            if (moment := _prefixed(match, run_date)) is not None:
                ends.append(moment)
        elif match := _LAYER_START.match(line):
            abandon()
            block = _Attempt(match.group(4))
        elif match := _LAYER_END.match(line):
            if block is None:
                raise ValueError(
                    f"'{line}' ends a layer block the Evidence never started."
                )
            block.source = match.group(4)
            minutes, seconds = int(match.group(6)), int(match.group(7))
            block.antal = int(match.group(5))
            # Whole minutes (GLOSSARY.md: Metric values are integers),
            # rounded half away from zero; the durations are never
            # negative, so adding half a minute and flooring is exact.
            block.duration_min = (minutes * 60 + seconds + 30) // 60
            record(block)
            block = None
        elif match := _LAYER_WAIT.match(line):
            abandon()
            source, output_layer = match.group(4), match.group(5)
            if output_layer not in layers:
                layers[output_layer] = ProcessFacts(
                    output_layer, source, "skipped", metrics={}
                )
        elif match := _SAVED_AT.match(line):
            saved.append(
                datetime(
                    int(match.group(6)),  # year
                    int(match.group(5)),  # month
                    int(match.group(4)),  # day
                    int(match.group(7)),
                    int(match.group(8)),
                    int(match.group(9)),
                    tzinfo=LOCAL_TZ,
                )
            )
        elif block is not None:
            # Inside a block: the pair mapping and the import's source
            # state what a close or an abandonment cannot.
            if match := _SYNC_TIL.match(line):
                if match.group(4) == block.output_layer:
                    block.source = match.group(5)
            elif match := _IMPORT_OF.match(line):
                block.source = match.group(4)
            elif _FEJL in line:
                block.errors += 1
            # Every other in-block line — progress, data connections,
            # sub-areas, dates saved into the layer — carries no Process
            # fact the samples or the production logs document.
    abandon()

    started = starts[0] if starts else saved[0] if saved else _stamp_moment(stamp)
    if ends:
        ended: datetime | None = ends[-1]
    elif not starts:
        # The prefix-less era: the file name's stamp is the moment the
        # log was finalized — the session's end, minute precision.
        ended = _stamp_moment(stamp)
    else:
        # A prefixed log with no end line: the Evidence shows no end.
        ended = None
    if ended is not None and ended < started:
        # The stamp is minute precision: a session cannot end before its
        # first evidenced moment, and the stamp's minute may state an
        # earlier whole minute than the anchors' seconds.
        ended = started
    return RunFacts(
        dedupe_id=started.strftime("%Y-%m-%dT%H:%M:%S"),
        started_at=started.astimezone(timezone.utc),
        ended_at=None if ended is None else ended.astimezone(timezone.utc),
        processes=list(layers.values()),
    )


def _process(attempt: _Attempt) -> ProcessFacts:
    """One attempt as a Process, with its Metrics.

    A closed attempt states its rows and duration; an abandoned one
    states neither — its Metrics are its Errors alone when it failed,
    and none at all when the Evidence shows no outcome ('unknown').
    """
    if attempt.antal is None:
        if attempt.errors:
            return ProcessFacts(
                attempt.output_layer,
                attempt.source or "",
                "failed",
                metrics={"errors": attempt.errors},
            )
        return ProcessFacts(
            attempt.output_layer, attempt.source or "", "unknown", metrics={}
        )
    failed = attempt.errors > 0 or attempt.antal < 0
    return ProcessFacts(
        attempt.output_layer,
        attempt.source or "",
        "failed" if failed else "success",
        metrics={
            # 'antal' is -1 on a total failure, but a partial import
            # shows its real count (NOTE.md): rows the session actually
            # inserted, so -1 counts as 0 rows.
            "rows_inserted": max(attempt.antal, 0),
            "duration_min": attempt.duration_min or 0,
            "errors": attempt.errors,
        },
    )


def _name_stamp(path: Path) -> str:
    """The file name's session timestamp, e.g. '20260512_2121'."""
    stamp = _NAME_STAMP.search(path.stem)
    if stamp is None:
        raise ValueError(
            f"{path.name} carries no DataSync<YYYYMMDD>_<HHMM> name timestamp."
        )
    return stamp.group(0)


def _run_date(stamp: str) -> date:
    """The session's date, from the file name's stamp — the log's own lines carry none."""
    return datetime.strptime(stamp[:8], "%Y%m%d").date()


def _prefixed(match: re.Match, run_date: date) -> datetime | None:
    """One line's optional HH:MM:SS prefix as local time; None when the era carries no prefix."""
    if match.group(1) is None:
        return None
    hour, minute, second = (int(group) for group in match.group(1, 2, 3))
    return datetime.combine(run_date, time(hour, minute, second), tzinfo=LOCAL_TZ)


def _stamp_moment(stamp: str) -> datetime:
    """The file name's stamp as Europe/Copenhagen local time."""
    return datetime.strptime(stamp, "%Y%m%d_%H%M").replace(tzinfo=LOCAL_TZ)
