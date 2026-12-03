# Mission: Extending GIS Driftmonitor

## Why

I want to be able to extend gis-driftmonitor myself — in particular, add new Jobs
and new Evidence sources on my own, following the codebase's existing patterns,
without depending on someone else to do it for me.

## Success looks like

- I can add a new Job end-to-end (samples, NOTE.md, parser module, seed config,
  registry, tests) and verify it by running the seed.
- I can add a new Evidence source (file glob or query) with the right retention
  policy, without code changes.
- I can explain *why* the architecture is data-driven, so my additions fit it
  rather than fight it.

## Constraints

- The codebase is the ground truth: `GLOSSARY.md`, `docs/decisions.md`, `src/`, `tests/`.
- The Scan (the monitor's real harvesting pass) is built (`scan.py`, decision 0007);
  the seed remains the development scaffolding the lessons build on.
- Every deployment fact lives in a gitignored JSON file in `config/`
  (`db.json`, `jobs.json`, `seed.json`), each documented by a tracked
  `*.example.json` (decision 0009).

## Out of scope

- Rebuilding or redesigning the existing parsers.
- The dashboard (not built yet).
- Generic Python/SQLAlchemy tutorials not tied to this repo.
