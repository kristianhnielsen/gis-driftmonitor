"""The monitor's single store — one database, one initialization script.

``monitor_db.py`` initializes ``monitor.db``, which holds both what the
monitor is told — the Jobs to watch, where their Evidence lives, and the
Rules each Scan checks them against — and what the monitor found: one thin
envelope per Run, its Processes, and their Metric values (decision 0004). The
store's tables land with the feature work that needs them; for now the
script creates the database empty and never touches an existing one.
"""
