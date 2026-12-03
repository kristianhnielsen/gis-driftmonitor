"""The monitor database's connection URL, loaded from ``config/db.json``
(decision 0009).

In development the URL points at a SQLite file (``monitor.db``); in
production at the monitor's schema in the SQL Server database. Switching
between the two is configuration only. ``config/db.json`` is not version
controlled — connection strings belong to the deployment, not the
source — so every installation starts from the tracked
``config/db.example.json``.
"""

import json
from pathlib import Path

DEFAULT_CONFIG = Path("config/db.json")
REQUIRED_KEY = "monitor_db_url"


def monitor_db_url(config_path: Path | str = DEFAULT_CONFIG) -> str:
    """Return the monitor database's connection URL from ``config/db.json`` in the working directory."""
    path = Path(config_path)
    if not path.exists():
        raise RuntimeError(
            f"Missing database config {path}. Copy config/db.example.json"
            " to config/db.json and set monitor_db_url (decision 0009)."
        )
    value = json.loads(path.read_text(encoding="utf-8")).get(REQUIRED_KEY)
    if not value:
        raise RuntimeError(
            f"Missing store connection URL {REQUIRED_KEY} in {path}."
            " The monitor database needs its URL (decision 0004)."
        )
    return value
