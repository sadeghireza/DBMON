# Backup-file retention

Each backup job has one retention policy. The policy decides which stored
files stay. Cleanup runs only on the files of that one job, inside its own
storage folder.

## The policy fields

| Field | Meaning |
| --- | --- |
| Keep days | Keep every successful run from the last N days. `0` turns the window off. |
| Keep at least copies | Always keep the newest N successful runs. |
| Daily | Keep the newest run of each of the newest N days. |
| Weekly | Keep the newest run of each of the newest N weeks. |
| Monthly | Keep the newest run of each of the newest N months. |
| Yearly | Keep the newest run of each of the newest N years. |
| Total size cap | Oldest files go until the job folder is at or below this many GB. `0` turns the cap off. |

A file is deleted only when no rule keeps it. A run that finished inside the
day window, one of the newest copies, or one bucket representative is safe.
Days, weeks, months and years use the job timezone. Weeks start on Monday.

The panel shows a plain summary next to the job, for example:
"daily 30 days, weekly 7, monthly 4, yearly 1, at least 7 copies, max 200 GB".

## What GFS means here

GFS is grandfather-father-son: keep one run per day, one per week, one per
month and one per year. "Daily 7" keeps the newest run of each of the last
seven days. "Weekly 4" keeps the newest run of each of the last four weeks,
even when several days in that week still exist. The buckets overlap; a run
kept by any bucket stays.

## Legal hold

A legal hold pins one run. Cleanup never deletes a held run, whatever the
policy or the size cap says. The run list shows who set the hold and when.
Release the hold to let the policy apply again. A preview never deletes a
held file.

## Chain safety

A full backup can be the parent of a differential, transaction-log, binary-log
or oplog run. Cleanup keeps the parent full run while a child run that still
needs it is inside the child's own retention policy. The preview and the
result list the reason, for example "needed by retained run 42 of chain job
log-job". The parent stays until that child run expires.

## Preview and confirm

"Cleanup preview" is a dry run. It reads the policy and shows:

- each file it would delete, with date, size, path and the reason it is out of
  policy;
- each file it would keep, with the reason (policy, legal hold or chain);
- the space that a confirm would free;
- runs that are `agent-side pending`.

A preview deletes nothing, writes no audit row and sends no alert. "Confirm
cleanup" applies the same plan. It deletes the manifest first, then the file,
marks each run `expired`, and writes one audit row with the policy before and
after, the removed run ids, the bytes freed and the skipped files. The job's
cleanup list shows these rows.

## Safety rules

- Cleanup reads only the storage target of the job and refuses a file outside
  that folder, a missing manifest, or a manifest that names another file.
- Cleanup never deletes a file that DBMON cannot verify.
- A run delivered by an agent gets the marker `agent-side pending`. The DBMON
  copy stays. Agent-side deletion is a later piece.
- The second destination has its own policy fields and its own cleanup.

## Agent jobs and the size cap

For a job that runs on an agent, the DBMON copy is kept and marked pending
when the policy says it is old. The size cap therefore counts that file until
the agent-side deletion piece removes it.
