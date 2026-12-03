"""Initialize the monitor database: ``monitor.db``.

``monitor.db`` is the monitor's single store (decision 0004): it holds both what
the monitor is told — the Jobs to watch, where their Evidence lives, the
Rules each Scan checks them against — and what the monitor found: one thin
envelope per Run, its Processes, and their Metric values (GLOSSARY.md).

This script creates the database empty; the store's tables land with the
feature work that needs them. Running it again never alters an existing
database.

Run it directly with::

    uv run python -m gis_driftmonitor.database.monitor_db
"""

import sqlite3
from contextlib import closing
from pathlib import Path

# The database this script initializes; matches monitor_db_url in
# config/db.json.
DB_NAME = "monitor.db"


def init(db_path: Path = Path(DB_NAME)) -> Path:
    """Create the monitor database as an empty SQLite database, if missing.

    An existing database is never wiped or altered: the only statement run
    against it re-writes SQLite's default ``user_version`` header value,
    which changes nothing. An existing file that is not a SQLite database
    fails loudly instead of being silently replaced.

    Returns the initialized database's path.
    """
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with closing(sqlite3.connect(db_path)) as conn:
            # 0 is SQLite's default user_version. Writing it anyway gives a
            # new file a real SQLite header instead of a 0-byte stub, and
            # fails loudly when an existing file is not a database.
            conn.execute("PRAGMA user_version = 0")
    except sqlite3.DatabaseError as exc:
        raise RuntimeError(
            f"Cannot initialize {db_path} as a SQLite database: {exc}"
        ) from exc
    return db_path


if __name__ == "__main__":
    print(f"monitor database ready: {init().resolve()}")
