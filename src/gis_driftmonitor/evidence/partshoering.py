"""Extract Run and Process facts from the partshoering Job's Evidence: one .log file per day.

Built on the format observed in the collected samples
(``samples/partshoering/NOTE.md``) and validated against the production
Evidence (kept out of this repository):
each line carries a full local timestamp (``Europe/Copenhagen``,
returned as UTC) and a log level; a layer block opens with
``=== Starter: <Source> --> <Output layer>`` and closes with
``Sluttid``, and one pass over the Job's layer blocks is one Run.
Unlike the datasync Evidence there is no Run envelope — and a file can
hold several Runs, so the Run's dedupe identity is its own start
timestamp, not the file name's.

The production Evidence documented what the samples could not:

* **A failed layer** (the samples' open NOTE.md question, now
  answered): the block reports ``ERROR ‼️ Fejl under opdatering: …``
  followed by a few unprefixed continuation lines, and then a
  ``Sluttid`` that closes it — with no ``Opdatering gennemført.``. Such
  a block is Process Status 'failed': the empty-and-refill never
  completed, so its fetched row count is not rows inserted (that Metric
  is absent), and it records one error and its duration.
* **A crashed pass**: the log ends mid-block, no ``Sluttid`` — the
  production Evidence holds a whole week of such crashes. The dangling
  block is Process Status 'unknown' (started, no outcome shown) with no
  Metrics, and the Run it belonged to records no End.
* **An older grammar**: in the older logs the blocks opened with
  ``=== Starter dataflytning ===`` and stated their pair in a
  ``→ Fra: <Source> --> <Output layer>`` line inside — the same file can
  mix both grammars (the tool was upgraded mid-day), so blocks are read
  one by one, each in whatever grammar it opens with.
* **One rewritten day** (a brief deployment experiment): the tool
  briefly carried its own
  Run envelope — ``START/SLUT proces=… run_id=…`` — plain ``Starter:``
  blocks closing with ``Sluttid for <Source>:`` and microsecond
  timestamps, and deployment failures that are whole Runs dying before
  any layer: an envelope, no Processes, no End.

The monitor's unit of record is the Process (decision 0003): each layer
block becomes one Process with its own status and Metrics. The Run is a
thin envelope that dates and groups them.

The samples are synthetic or scrubbed (their dates are February 2099);
this module still fails loudly on anything neither the samples nor the
production logs document.
"""

import re
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from gis_driftmonitor.evidence.datasync import LOCAL_TZ, ProcessFacts, RunFacts

# One Evidence file per day (NOTE.md): 'log_partshoering_2099-02-01.log'.
_NAME_STAMP = re.compile(r"^log_partshoering_(\d{4}-\d\d-\d\d)$")

# Every content line: '<YYYY-MM-DD HH:MM:SS,mmm> | <LEVEL> | <message>'.
# The message may be empty — the blank INFO line that precedes each Run
# pass (NOTE.md: meaning unconfirmed, treated as noise).
_LOG_LINE = re.compile(
    r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d{3}\s*\|\s*(\S+)\s*\|\s?(.*)$"
)
# The log levels the production logs document: INFO for every fact, and
# ERROR for a failed layer's report (its continuation lines carry no
# log-line shape at all).
_INFO = "INFO"
_ERROR = "ERROR"

# One layer block, in the grammar the samples document: '=== Starter:
# <Source> --> <Output layer>' — the source view is the Source, the
# target table it empties and refills is the Output layer.
_BLOCK_START = re.compile(r"^=== Starter: (\S+) --> (\S+)$")
# In the older grammar the block opens unnamed,
# and its '→ Fra: <Source> --> <Output layer>' line states the pair.
_OLD_BLOCK_START = "=== Starter dataflytning ==="
_FRA = re.compile(r"^→ Fra: (\S+) --> (\S+)$")
# One rewritten day (2026-10-15) opened blocks plainly and closed them
# named, with microsecond timestamps; its rows and success markers name
# their layer instead of carrying the arrow.
_PLAIN_START = re.compile(r"^Starter: (\S+) --> (\S+)$")
_BLOCK_END_FOR = re.compile(r"^Sluttid for \S+: \d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+$")
_ROWS_FOR = re.compile(r"^\S+: (\d+) rækker hentet$")
_DONE_FOR = "Opdatering gennemført: "
# 'Sluttid: <timestamp>' closes the block; in between, '<N> rækker
# hentet.' states the rows fetched (fetched = inserted only on success,
# NOTE.md) and 'Opdatering gennemført.' is the layer's success marker.
_BLOCK_END = re.compile(r"^Sluttid: \d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
_ROWS = re.compile(r"^→ (\d+) rækker hentet\.$")
_DONE = "→ Opdatering gennemført."
# The rewritten day's own Run envelope — the one grammar that has one:
# 'START proces=<name> run_id=<uuid>' opens a Run, and a Run
# whose start is followed straight by an ERROR report is one that died
# before touching any layer (an arcpy deployment failure, that day).
_RUN_OPENS = re.compile(r"^START proces=\S+ run_id=\S+$")
_RUN_CLOSES = re.compile(r"^SLUT proces=\S+ run_id=\S+$")
# The failed layer's report: '‼️ Fejl under opdatering: <tool error>'.
_FAILED = "Fejl under opdatering"


class _Block:
    """One layer block as the log's lines state it, mutable while open."""

    def __init__(self, started_at: datetime) -> None:
        self.started_at = started_at
        self.output_layer: str | None = None  # the pair arrives with the
        self.source: str | None = None  # 'Fra' line in the older grammar
        self.rows: int | None = None  # the 'rækker hentet' count; None until stated
        self.done: bool = False  # the block reported 'Opdatering gennemført.'
        self.failed: bool = False  # an ERROR line reported inside the block


def log_files(directory: Path | str) -> list[Path]:
    """A directory's .log Evidence files, one per day, by date (NOTE.md).

    Files without the ``log_partshoering_<YYYY-MM-DD>`` name are not
    Evidence and are skipped (``NOTE.md``, for instance). Raises
    ValueError when two files cover the same day: then the day's Evidence
    is ambiguous.
    """
    directory = Path(directory)
    by_day: dict[str, Path] = {}
    for path in sorted(directory.iterdir()):
        if not path.is_file() or path.suffix.lower() != ".log":
            continue
        stamp = _NAME_STAMP.match(path.stem)
        if stamp is None:
            continue
        if stamp.group(1) in by_day:
            raise ValueError(
                f"Two Evidence files cover {stamp.group(1)}:"
                f" {by_day[stamp.group(1)].name} and {path.name}:"
                " cannot tell the day's Runs apart."
            )
        by_day[stamp.group(1)] = path
    return [by_day[day] for day in sorted(by_day)]


def runs(directory: Path | str) -> Iterator[tuple[RunFacts, tuple[Path, ...]]]:
    """Every Run the directory's Evidence documents, each with its file."""
    for path in log_files(directory):
        for facts in parse_file(path):
            yield facts, (path,)


def parse_file(log_path: Path | str) -> list[RunFacts]:
    """Extract one Evidence file's Runs, each with its Processes.

    One Run is one pass over the layer blocks (NOTE.md): a ``Starter``
    line for a layer pair already seen in the current pass starts a new
    Run. The Run's start is the first block's ``Starter`` timestamp, its
    end the last block's ``Sluttid`` — there is no Run envelope. Each
    Process's status: a block that reports ``Opdatering gennemført`` is
    ``success``; one that closes without it is ``failed`` (the layer's
    empty-and-refill never completed); a block the log ends inside is
    ``unknown``, and its Run records no End.

    Raises ValueError on anything the samples and the production logs do
    not document: a log level other than INFO or ERROR, an ERROR line
    outside any layer block, a line that is not a log line, a block
    opened again before its ``Sluttid``, a ``Sluttid`` without a block, a
    block that closes without its pair or row count, and a block that
    reports success without stating its rows.
    """
    log_path = Path(log_path)
    collected: list[RunFacts] = []
    # The Run being read: its start, its last block's 'Sluttid', and its
    # Processes by layer pair.
    started: datetime | None = None
    ended: datetime | None = None
    processes: dict[tuple[str, str], ProcessFacts] = {}
    block: _Block | None = None
    # Inside a failed layer's tool-error report: the continuation lines
    # carry no log-line shape and no facts.
    in_error_report = False

    def pair_of(open_block: _Block) -> tuple[str, str]:
        if open_block.output_layer is None or open_block.source is None:
            raise ValueError(
                f"{log_path.name}: layer block closes without stating its"
                " pair: the layer cannot be known."
            )
        return open_block.output_layer, open_block.source

    def take_pair(open_block: _Block, source: str, output_layer: str) -> None:
        """Give the open block its pair, splitting the Run on a repeat."""
        nonlocal started, ended, processes
        if (output_layer, source) in processes:
            # The Job started over: a layer pair repeating within one
            # pass opens a new Run (NOTE.md — no envelope marks it).
            collected.append(_close_run(started, ended, processes))
            started, ended, processes = None, None, {}
        open_block.output_layer, open_block.source = output_layer, source
        if started is None:
            started = open_block.started_at

    for number, line in enumerate(
        log_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line or set(line) == {"-"}:
            continue  # blank line or the dashed block separator (no timestamp)
        match = _LOG_LINE.match(line)
        if match is None:
            if in_error_report:
                continue  # the tool's error continuation, not a log line
            raise ValueError(
                f"{log_path.name}, line {number} is not a log line the samples"
                f" document: '{line}'."
            )
        stamp, level, message = match.groups()
        if level not in (_INFO, _ERROR):
            raise ValueError(
                f"{log_path.name}, line {number} carries log level {level}:"
                " the logs document only INFO and ERROR."
            )
        moment = _local(stamp)
        in_error_report = level == _ERROR
        if level == _ERROR:
            if block is not None:
                # The failed layer's report, always inside its block in
                # the production logs: the block did not complete.
                block.failed = True
            elif started is not None:
                # A failure of the whole Run — the rewritten day's
                # deployment failures: it records no End, and whatever
                # Processes it completed before dying stand.
                collected.append(_close_run(started, None, processes))
                started, ended, processes = None, None, {}
            else:
                raise ValueError(
                    f"{log_path.name}, line {number}: an ERROR line outside"
                    " any layer block or Run cannot be attached to anything."
                )
            continue

        if _RUN_OPENS.match(message):
            # The rewritten day's Run envelope: it opens a Run where the
            # pair-repeat rule opens them in every other grammar.
            if block is not None:
                raise ValueError(
                    f"{log_path.name}: a Run envelope opens while a layer"
                    " block is still open: the Evidence shows no layer end."
                )
            if started is not None:
                collected.append(_close_run(started, ended, processes))
            started, ended, processes = moment, None, {}
            continue
        if _RUN_CLOSES.match(message):
            continue  # the Run's End is its last block's 'Sluttid'

        start = _BLOCK_START.match(message)
        plain = _PLAIN_START.match(message)
        end = _BLOCK_END.match(message)
        end_for = _BLOCK_END_FOR.match(message)
        fra = _FRA.match(message)
        if start is not None or plain is not None:
            if block is not None:
                raise ValueError(
                    f"{log_path.name}: layer block for {block.output_layer} is"
                    " opened again before its 'Sluttid' line: the Evidence"
                    " shows no layer end."
                )
            block = _Block(moment)
            source, output_layer = (start or plain).groups()
            take_pair(block, source, output_layer)
        elif message == _OLD_BLOCK_START:
            # The older grammar opens unnamed — or the same line twice,
            # which the old tool wrote at the top of its log. The pair
            # arrives with the block's 'Fra' line; a second open before
            # anything was stated is that duplicate, not a surprise.
            if block is not None and block.source is None and block.rows is None:
                continue
            if block is not None:
                raise ValueError(
                    f"{log_path.name}: layer block for {block.output_layer} is"
                    " opened again before its 'Sluttid' line: the Evidence"
                    " shows no layer end."
                )
            block = _Block(moment)
            if started is None:
                started = moment
        elif fra is not None:
            if block is None:
                raise ValueError(
                    f"{log_path.name}, line {number}: '{message}' states a"
                    " pair no layer block started."
                )
            take_pair(block, fra.group(1), fra.group(2))
        elif end is not None or end_for is not None:
            if block is None:
                raise ValueError(
                    f"{log_path.name}, line {number}: '{message}' ends a layer"
                    " block the Evidence never started."
                )
            processes[pair_of(block)] = _close_block(log_path.name, block, moment)
            ended = moment
            block = None
        elif block is None:
            continue  # the blank-message line that precedes each pass
        elif rows := _ROWS.match(message):
            block.rows = int(rows.group(1))
        elif end_for_rows := _ROWS_FOR.match(message):
            block.rows = int(end_for_rows.group(1))
        elif message == _DONE:
            block.done = True
        elif message.startswith(_DONE_FOR):
            block.done = True
        # The block's copy/empty/insert steps carry no facts; so does any
        # other in-block line the logs show.

    if block is not None:
        # The log ends mid-block: the pass crashed, and its last block
        # shows a start but no outcome. The Run it belonged to records no
        # End — what happened after is nothing the Evidence shows.
        processes[pair_of(block)] = ProcessFacts(
            block.output_layer, block.source, "unknown", metrics={}
        )
        collected.append(_close_run(started, None, processes))
        return collected
    if started is not None:
        collected.append(_close_run(started, ended, processes))
    return collected


def _close_block(log_name: str, block: _Block, ended: datetime) -> ProcessFacts:
    """One closed layer block as a Process, with its Metrics.

    Raises ValueError when a block that reports success states no rows:
    the production logs' success always carries its fetched count, so a
    success without it is a format surprise.
    """
    duration = (ended - block.started_at).total_seconds()
    if duration < 0:
        raise ValueError(
            f"{log_name}: layer block for {block.output_layer} ends before it"
            " starts: the Evidence shows a negative duration."
        )
    if block.done and not block.failed:
        if block.rows is None:
            raise ValueError(
                f"{log_name}: layer block for {block.output_layer} reports"
                " success without its 'rækker hentet' count: the Evidence"
                " shows no rows inserted."
            )
        return ProcessFacts(
            block.output_layer,
            block.source,
            "success",
            metrics={
                # The target is emptied and refilled, so fetched =
                # inserted (NOTE.md).
                "rows_inserted": block.rows,
                # Whole minutes (GLOSSARY.md: Metric values are integers),
                # rounded half away from zero. The block's duration is
                # never negative, so adding half a minute and flooring is
                # exact.
                "duration_min": int(duration + 30) // 60,
            },
        )
    # The block never completed — a failure report or a missing success
    # marker: the empty-and-refill did not happen, so the fetched count
    # is not rows inserted (absent, not zero).
    return ProcessFacts(
        block.output_layer,
        block.source,
        "failed",
        metrics={
            "duration_min": int(duration + 30) // 60,
            "errors": 1,
        },
    )


def _close_run(
    started: datetime, ended: datetime | None, processes: dict[tuple[str, str], ProcessFacts]
) -> RunFacts:
    """The Run being read, closed: its envelope and its Processes.

    The Run's dedupe identity is its own start timestamp in canonical
    local form — the file name gives only the day, and one file can hold
    several Runs (NOTE.md).
    """
    return RunFacts(
        dedupe_id=started.strftime("%Y-%m-%dT%H:%M:%S"),
        started_at=started.astimezone(timezone.utc),
        ended_at=None if ended is None else ended.astimezone(timezone.utc),
        processes=list(processes.values()),
    )


def _local(stamp: str) -> datetime:
    """One log line's timestamp as Europe/Copenhagen local time."""
    return datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=LOCAL_TZ)
