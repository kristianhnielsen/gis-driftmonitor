# GIS Driftmonitor

One place to see whether the GIS department's scheduled jobs ran, how they went, and what they touched — built by harvesting evidence the jobs already leave behind.

## Language

**Job**:
One independently monitored, scheduled script, usually a legacy one started by Windows Task Scheduler on a GIS server.
_Avoid_: Sync, sync script, task, process

**Run**:
One execution of a Job: a start and an end that date and group its Processes. A thin envelope — status and numbers live on the Processes.
_Avoid_: Sync execution, run status, execution

**Process**:
One layer sync within a Run: the Run's work on a single layer pair, or its recorded skip when the layer's interval was not met. The unit the monitor records, judges and reports.
_Avoid_: Layer, sync, row, sub-run

**Process Status**:
How a Process went: success (synced), failed (attempted but reported problems), skipped (its recorded skip — the layer's interval was not met), or unknown (Evidence exists but cannot be interpreted).
_Avoid_: result, state, outcome, run status

**Output layer**:
The GIS layer a Process syncs its Source into — half of a Process's identity.
_Avoid_: GIS feature, target, destination layer

**Source**:
The FOT feature a Process syncs from into its Output layer — the other half of a Process's identity.
_Avoid_: FOT feature, input, origin

**Evidence**:
Whatever a Job leaves behind that tells us about its Runs: lines in a log file, rows in a CSV, or rows in a database table.
_Avoid_: Output, output file, log

**Evidence source**:
One configured place to look for a Job's Evidence: either a file location on a Server or a query against a database the Job writes to.
_Avoid_: Input, feed

**Missed**:
The finding that a Job was expected to run by a certain time and left no evidence of a Run. Not a Run itself.
_Avoid_: Skipped, not run

**Scan**:
One pass of the monitor that reads all Evidence sources, records new Runs and their Processes, and detects Missed Runs and Anomalies.
_Avoid_: Sync, import

**Metric**:
A named integer pulled from a Process's Evidence, such as rows inserted, error count, or a duration in whole minutes — true/false is recorded as 0/1.
_Avoid_: Stat, count, KPI, number

**Anomaly**:
A Metric value on a Process that lies too far from that layer pair's recent history, or breaks an absolute limit set for the Job. Recorded alongside the Process's Process Status, never replacing it.
_Avoid_: Alarm, alert, outlier

**Server**:
A Windows machine that hosts and schedules Jobs (named by the deployment's own `config/jobs.json`).
_Avoid_: Host, machine

**Rule**:
The per-Job and per-layer-pair configuration a Scan judges Runs against: how often the Job is expected to Run, and which Metrics are checked with which absolute limits — set for the whole Job, or for one layer pair to override them.
_Avoid_: Config, setting