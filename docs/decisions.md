# Decisions

The monitor's architecture decisions, in the order they were made. Each
number is the stable citation ID: code, tests and docs cite "decision NNNN".

Two numbers are absent: 0001 (a separate config and runs database) was
retired when its two stores merged (decision 0004), and 0002 (passive
harvesting) was never written down; its doctrine lives in
`src/gis_driftmonitor/evidence/__init__.py`.

## 0003 — The monitor records and judges Processes, not Runs

A datasync Run syncs 120 layer pairs; a run-level `warning` hides which 12
layers failed, for how long, and how far their row counts drifted. The unit
the store records, judges and reports is therefore the Process, one layer
sync within a Run: its own Process Status and Metrics, its Anomalies judged
against its layer pair's own history. The Run remains a thin envelope
(start, end, dedupe identity) — Missed detection needs "did the Job run at
all", and datasync Evidence is filed per Run. Run-level status and Metrics
are not stored; rollups are derived on demand from the Processes.
Rejected: Runs as the unit of record with per-layer detail beneath —
faithful to the Evidence's file-per-run shape, but the interesting facts
stay one join away from every question the monitor exists to answer.

## 0004 — One database: monitor.db holds what the monitor is told and what it found

The first shape was two stores — `config.db` for Jobs, Evidence sources and
Rules, `runs.db` for Run envelopes, Processes and Metric values (decision
0001) — so found history could be wiped without losing hand-entered
configuration. The split cost a real foreign key: Runs could reference Jobs
only by a text-key convention, which SQLite cannot enforce across files.
One `monitor.db` behind one connection URL (`db.json`, decision 0009) makes
the Run→Job reference a real foreign key; the idempotent seed already
reproduces the configuration, so the wipe-convenience was worth little. In
production all tables land in one `driftmonitor` schema in the SQL Server
database.

Metric values are integers, not floats: counts dominate the Evidence,
true/false is 0/1, durations are whole minutes rounded half away from zero —
and one integer keeps `metric_definition`'s limits (`min_value`/`max_value`)
always comparable to the values they judge. Metric names have no foreign key
to `metric_definition`: a Metric is recorded before its definition exists;
definitions judge, they do not gate what gets recorded. Rejected: typed
columns per value kind (int, float, bool, string) — more machinery than the
questions need.

## 0005 — Metric rules are configured per layer pair, not per Job or per Process

The first cut keyed rules on `(job_key, name)`: absolute limits per Metric
for every layer of the Job. A Job-wide rule cannot say that one layer must
insert 10,000 rows while its siblings are fine with none. Rules are scoped
to the layer pair, `(job_key, output_layer, source, name)`; a NULL layer
pair is the Job-wide default a layer-pair rule overrides, and the most
specific rule wins. The layer pair is what recurs across Runs, the one
identity a rule can be written against in advance. Rejected: keying by the
Process's own id — the id is minted only when the Run is recorded, so the
rule could be written only after the Run it judges and would never judge
another. SQLite treats NULLs as distinct in a UNIQUE index, so the writers
guard against two Job-wide rows for the same `(job_key, name)` themselves.

## 0006 — Evidence retention is a per-source policy with a keep window, not a flag

The first cut was a boolean on `evidence_source`: flagged files were deleted
the moment their facts were committed — destroying the raw Evidence, the
one thing that can settle a later doubt about the recorded facts. The
policy is its own table, `evidence_retention`, one row per source:
`delete_after_parse` says a harvest may delete the source's files at all,
`keep_days` says how many days they stay after their Run started. No row:
the Evidence is kept forever — the store's default posture is that Evidence
is only ever read unless the store says otherwise; the policy means nothing
for kind 'query'. The window counts days from the Run's own `started_at`
(UTC), not from when the Run was recorded: how old the Evidence is, not how
long the store has known about it. A file documenting several Runs goes only
once its newest Run has aged past the window, so any recent Run can still
be checked; and deletion happens only after the facts are committed, so a
failed harvest keeps everything it read. Rejected: counting Runs instead of
days — it ties the window to the Job's schedule ("7" means a week only for a
daily Job). Days mean "the past week" for every Job.

## 0007 — The Scan is driven by the store, and findings are recorded, not derived

The Scan reads no paths of its own: Jobs, Evidence sources, Metric Rules and
retention policies come from the store (decision 0004), and the pass runs
wherever the store's connection URL (`db.json`) points — dev SQLite or the
production SQL Server schema alike (the seed, by contrast, is scaffolding
reading folders named in its own `seed.json`, decision 0009). Parsers stay
untouched: the registry is keyed by `job.parser` (`datasync`,
`partshoering`), each parser keeps its `runs(directory)` contract, and a
Job's file sources are globs, so the Scan groups them by the glob's folder
and harvests each unique folder once (a parser needs a whole folder: the
datasync parser pairs each `.txt` with its `.csv`); `uq_run_job_dedupe`
makes a repeated harvest harmless anyway. A pass skips, but never silently:
a Job with no parser or an unknown parser name, a query-kind source (query
harvesting is not built) and an unreadable folder (an unreachable share,
OSError) are each reported in the pass's result, and one bad Job never
stops the others. A format surprise is not a skip: the parsers' ValueError
aborts the whole pass — a scheduled Scan that guessed would record fiction.
A dry-run mode runs the pass inside a transaction that rolls back: the
counts report what would be committed, and no Evidence is deleted.

Findings are the store's, not the view's: judged on a dashboard at every
view, nothing records what was flagged when, so nothing can be audited or
followed up. The `finding` table makes them durable: kind (`missed`,
`anomaly`), the offending Process, Metric name and value for an Anomaly,
`detected_at` (the pass's clock), `resolved_at` (NULL: still open).

* **Missed** (GLOSSARY.md) is derivable with zero extra state: the last
  Run's `started_at` plus the Job's `max_interval_h` and `grace_h` against
  the pass's clock. Inactive Jobs are never Missed; a Job with no Run has
  no anchor and is left unjudged. One finding per miss: while a Job is
  overdue, repeated passes see the open finding and record nothing; a pass
  that finds it on schedule again resolves it.
* **Anomaly** is judged when the Scan records the Process, against the most
  specific Rule for its layer pair and Metric (decision 0005), recorded
  alongside the Process Status, never replacing it. `uq_finding_process_name`
  makes re-judging the same Process and Metric impossible; Runs recorded
  another way (the dev seed) are not re-judged. The statistical `anomaly_k`
  engine stays deferred until Scans have built history.

The seed keeps its own recording code, an accepted duplication: touching
scaffolding that will retire would churn its tests for no gain. The
rejected shared recorder extracted from `seed_runs` remains the merge point
if the two ever drift.

## 0008 — Production configuration is a versioned module, not rows typed by hand

> **Superseded by decision 0009**: configuration moved from a versioned
> module to gitignored JSON files, so the repository could be published
> without its deployment's internal facts.

The production posture was "rows entered by hand" (NOTES.md): a store on
SQL Server, its Jobs, Evidence sources and Rules typed in by whoever sets
the monitor up. Hand-typed rows live nowhere: they cannot be reviewed,
diffed or re-created when the store is rebuilt, and a typo'd layer pair or
connection URL lands silently. So configuration moved to a versioned
module, `config.py`: the Jobs to watch and where their Evidence lives, as
plain data, written into the store by an idempotent `write_config`. The
module is the "by hand" — a reviewed file stating what the monitor should
watch — and one call brings the store in line with it (decision 0004). Jobs
are brought in line entirely (the module is their source of truth);
Evidence sources are insert-only (a source's identity is its location: a
changed location is a new row, the old one deleted by hand); Metric Rules
start absent (judging production before its history is scanned would only
re-create the seed's demonstrative noise); Retention stays the store's call
(decision 0006), so production Evidence is kept until a policy is entered
deliberately. Rejected: `seed_config` — scaffolding built to exercise the
store's shape with invented Jobs, placeholder retention and demonstrative
limits. `seed.py` stays untouched (the tests and lessons still use it), but
the control center no longer seeds: `main` initializes, configures and
scans, and nothing synthetic reaches the store again.

## 0009 — Configuration lives in gitignored JSON files, not in version control

Supersedes decision 0008 (production configuration as a versioned module).

The deployment facts — the store's connection URL, the Jobs to watch, where
each Job's Evidence lives (server names, share paths, database tables), the
seed's placeholder facts — are installation facts, not source code:
versioning them meant versioning internal server names and table names
into a repository meant to be published, and the configuration was the one
thing standing between the code and a public release. Each kind now lives
in its own JSON file, loaded at runtime and kept out of version control:
`db.json` (the connection URL), `jobs.json` (the Jobs and Evidence sources
`write_config` writes into the store), `seed.json` (the development seed's
facts), each with a tracked `*.example.json` — a minimal generic schema
example a new installation starts from. The demo configuration that works
against the repository's own synthetic sample Evidence is test data
(`tests/fixtures/seed.demo.json`).

Everything decision 0008 wanted survives: the "rows entered by hand" stay a
reviewed, diffable file the repository does not carry, and `write_config`
keeps its idempotent role — Jobs updated to the file's facts, sources
insert-only, no Rules, no retention. Rejected: the versioned module with
placeholder names — it keeps the shape of the facts but not their truth:
every deployment immediately diverges, and a placeholder still documents
which internal things exist. A gitignored file leaves nothing behind: what
is not in the repository is not in the repository.
