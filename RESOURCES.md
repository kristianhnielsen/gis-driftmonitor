# GIS Driftmonitor Resources

## Knowledge

- [Project glossary: `GLOSSARY.md`](GLOSSARY.md)
  The project's constitution — strict vocabulary (Job, Run, Process, Process
  Status, Output layer, Source, Evidence, Evidence source, Missed, Scan,
  Metric, Anomaly, Server, Rule) with banned synonyms. Use for: every term
  in every lesson; the naming discipline for new Jobs and sources.
- [Project decisions: `docs/decisions.md`](docs/decisions.md)
  The monitor's architecture decisions in one file, numbered in the order
  they were made; code, tests and docs cite them as "decision NNNN". The
  load-bearing ones:
  - **0004 (single monitor database)**: why configuration (what the monitor
    is told) and findings (what it found) both live in one monitor
    database. Use for: understanding why a Job *is* a row.
  - **0005 (metric rules per layer pair)**: Job-wide vs layer-pair Rule
    overrides, most-specific-wins. Use for: writing a new Job's
    `metric_definitions` entries.
  - **0006 (evidence retention)**: the optional `evidence_retention` policy
    (delete_after_parse, keep_days). Use for: adding retention to a file
    Evidence source.
  - **0009 (gitignored JSON configuration)**: why every deployment fact —
    the store's URL (`config/db.json`), the Jobs and Evidence sources
    (`config/jobs.json`), the seed's facts (`config/seed.json`) — lives
    in a JSON file the repository does not carry, each documented by a
    tracked `*.example.json` in `config/`. Use for: where to state any new
    fact, and what a fresh clone must copy first.
- [Source: `src/gis_driftmonitor/seed.py`](src/gis_driftmonitor/seed.py)
  The dev-side registration — the seed is development scaffolding: the Jobs,
  Evidence folders, sources and Metric Rules stated in `config/seed.json`
  (schema: `config/seed.example.json`), loaded by `load_seed`, and the
  `_HARVESTERS` registry. Use for: the exact template for every extension.
- [Source: `src/gis_driftmonitor/config.py`](src/gis_driftmonitor/config.py)
  The production registration: `write_config` brings the store in line with
  the gitignored `config/jobs.json` (schema: `config/jobs.example.json`) —
  Jobs updated to the file's facts, Evidence sources insert-only, no Rules,
  no retention (decision 0009). Use for: where a new Job's production
  facts go.
- [Source: `src/gis_driftmonitor/scan.py`](src/gis_driftmonitor/scan.py)
  The Scan, the monitor's real harvesting pass: driven by the store, no
  paths of its own, it records Runs, Processes and Metric values, judges
  them against the Job's Rules (the parser registry keyed by the Job's
  `parser` value) and files the durable findings (`missed`, `anomaly`);
  `dry_run` reports without committing (decision 0007). Use for: what
  happens to a Job once it is registered.
- [Source: `src/gis_driftmonitor/evidence/`](src/gis_driftmonitor/evidence/__init__.py)
  The parser doctrine (one module per Job's Evidence format, passive harvesting,
  fail loudly) and the two reference parsers. `partshoering.py` is the simplest
  existing parser to model a new one on. Use for: the parser contract.
- [Sample Evidence: `samples/`](samples/datasync/NOTE.md)
  The collected Evidence each parser is built on: `samples/<job-key>/`
  and its NOTE.md, the format's documentation. Gitignored — real internal
  facts, never published. Use for: the ground truth when writing or
  re-checking a parser.
- [Source: `src/gis_driftmonitor/database/monitor_tables.py`](src/gis_driftmonitor/database/monitor_tables.py)
  The schema as architecture: the told half (`job`, `evidence_source`,
  `evidence_retention`, `metric_definition`) and the found half (`run`,
  `process`, `metric_value`, `finding`), with their CHECK constraints. Use
  for: what a Job, an Evidence source and a finding *are*.
- [Tests: `tests/`](tests/test_evidence_partshoering.py)
  `tests/test_evidence_partshoering.py` and `tests/test_evidence_datasync.py`
  pin the two parsers' extraction contracts; `tests/test_seed.py` pins the
  seeded counts; `tests/test_scan.py` pins the pass and its findings. Run
  with `uv run pytest`. Use for: how to verify an extension.

## Wisdom (Communities)

- GIS department colleagues (server operators, job owners)
  Use for: the human facts every Job config needs — owner, real schedule,
  Evidence location. The seed's TODOs point here.

## Gaps

- The repo is the only source of truth. `README.md` is currently empty.
- Decision 0002 (passive harvesting) is cited in docstrings but was never
  recorded as a decision — the doctrine lives in `evidence/__init__.py`.
- The sample Evidence (`samples/`) is gitignored, but the parser, seed and
  Scan tests run against it: the suite only passes where it exists.
- The dashboard is not built: no resource yet covers reporting on the store.
