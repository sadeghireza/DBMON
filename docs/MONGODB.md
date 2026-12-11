# MongoDB

DBMON backs up MongoDB 4.4, 5.0, 6.0, 7.0 and 8.0 with the MongoDB tools on
the DBMON host. The backup user is a normal database account with the three
built-in backup roles.

## What a backup is

| Kind | What DBMON runs | Result |
| --- | --- | --- |
| `full` | `mongodump --uri … --gzip --archive=<folder>/dbmon_<prefix>_<stamp>.archive` | One archive in the job folder, then copied into the artifact store with its SHA-256. |
| `differential` | nothing | Refused: MongoDB has no differential backup. Use the oplog kind. |
| `transaction_log` | `mongodump --db local --collection oplog.rs --query '{ts: {$gt: …}}'` | The oplog window from the parent full dump to now, as a gzip archive, with the start stamp, end stamp and term in the run details. |

On a replica set, a full run adds `--oplog`. The MongoDB manual allows
`--oplog` only for a whole-instance dump, so a full run on a replica set dumps
every database and the restore filters the job's database with `--nsFrom`
and `--nsTo`. On a standalone server the full run dumps only the job database
and writes no oplog information.

A full run on a replica set writes one small marker file beside the archive,
`…archive.oplog.json` (mode 0600), with the oplog timestamp and term. The
next oplog run starts at that timestamp, so the copy covers only the window
that the full dump does not hold. When no marker is there, the run starts at
the oldest oplog entry and records that choice in `start_source`.

A point-in-time run needs a replica set. When the server is a standalone with
no oplog, DBMON refuses with one sentence that names `replSetName` and
`rs.initiate()`.

## The backup user

Create one account on the `admin` database. It needs the built-in `backup`
role, the built-in `restore` role (for the scratch restore test) and
`clusterMonitor`. Never use `root`.

```js
db.getSiblingDB("admin").createUser({
  user: "dbmon",
  pwd: "change-me",
  roles: [
    { role: "backup", db: "admin" },
    { role: "restore", db: "admin" },
    { role: "clusterMonitor", db: "admin" }
  ]
})
```

| Role | Why |
| --- | --- |
| `backup` | `mongodump`, and the oplog read |
| `restore` | `mongorestore` into `dbmon_verify_<hex>` |
| `clusterMonitor` | `serverStatus`, the oplog window and the hello command |

`restore` also allows `dropDatabase`, which DBMON uses on the scratch database
only. Keep this account off production write paths: never grant
`readWriteAnyDatabase` or `root`.

The password travels only inside one `--uri` argument to the tools. It is not
a separate argument, not a run detail, not a manifest value and not an error
message. DBMON redacts the raw and percent-encoded password from tool output
before it reaches a run record.

## Restore

1. Pick the full run in the panel and run **restore test**. DBMON creates
   `dbmon_verify_<hex>` on the same server, loads the archive with
   `mongorestore --gzip --archive … --nsFrom '<db>.*' --nsTo 'dbmon_verify_<hex>.*'`,
   compares collection names and document counts, then drops the scratch
   database in `finally`. If the drop fails, the run says
   `CLEANUP FAILED: ...` and the database must be dropped by hand.
2. For a real restore, load the newest full archive into an empty database:

   ```sh
   mongorestore --uri "mongodb://dbmon@host:27017/?authSource=admin" \
     --gzip --archive=dbmon_full_20260101T020000.archive \
     --nsFrom 'app.*' --nsTo 'app.*'
   ```

3. Replay the oplog window on top of it. `mongorestore --oplogReplay` reads
   the oplog slice that the archive holds:

   ```sh
   mongorestore --uri "mongodb://dbmon@host:27017/?authSource=admin" \
     --gzip --archive=dbmon_full_20260101T020000_oplog.archive \
     --oplogReplay --nsFrom 'local.oplog.rs' --nsTo 'local.oplog.rs'
   ```

   For a window copy made with `--query`, use `--oplogReplay` with the
   `oplogLimit` timestamp from the run details so the replay stops at the
   recorded end stamp.

## Limits

- A differential backup does not exist. The kind is refused on purpose.
- A standalone server has no oplog, so there is no point-in-time recovery.
- `mongodump --oplog` dumps the whole instance, not one database.
- A sharded cluster needs a stopped balancer for a consistent dump; DBMON does
  not stop it.
- The archive holds no users and roles when it is restored into a scratch
  database, so a restore test does not check authentication data.
- The storage engine key file and the key management server are not copied.
  An encrypted deployment needs the same key on the restore target.
- The dump folder is local to the DBMON host. A remote agent cannot write a
  local path for another host.

## Configuration

```env
DBMON_MONGO_SHELL_PATH=/usr/bin/mongosh
DBMON_MONGO_DUMP_PATH=/usr/bin/mongodump
DBMON_MONGO_RESTORE_PATH=/usr/bin/mongorestore
DBMON_MONGO_MIN_FREE_MB=512
```

Each server row can also carry an exact `mongosh` path, like `sqlcmd` for SQL
Server. Empty paths fall back to `PATH`; `mongo` is used when `mongosh` is
absent.
