# Oracle support

DBMON backs up Oracle with Data Pump (`expdp`). It reads the version, the
privilege state and a fingerprint with the thin driver `oracledb`, so a host
needs no Oracle Instant Client. Data Pump still needs the client binaries.

The same table is in the panel, on the **Oracle support** page. The panel
reads it from `GET /api/oracle/compatibility`, so the page and this file come
from one source of truth in `app/adapters/oracle_compat.py`.

## Compatibility table

| Family | Backup | Data Pump client | Least privileges | Not supported |
| --- | --- | --- | --- | --- |
| Oracle 19c | supported | `expdp` from the 19c client or newer, never older | `CREATE SESSION`, `SELECT_CATALOG_ROLE`, `EXP_FULL_DATABASE` or narrower `SELECT` grants plus `DBMON_ORACLE_OWNERS`, `READ` on the DIRECTORY object, `CREATE USER`/`DROP USER` on the test server only, `IMP_FULL_DATABASE` or narrower object grants on the test server only | RMAN level 0/1, archived redo logs and point-in-time recovery, CDB root or single PDB backup, encrypted tablespaces without the wallet |
| Oracle 21c | supported | `expdp` from the 21c client or newer, never older | same as 19c | same as 19c |
| Oracle 23ai | supported | `expdp` from the 23ai client or newer, never older | same as 19c | same as 19c, plus no check of a vector index rebuilt by the server after import |
| Oracle 12c | read-only best effort | not used | `CREATE SESSION`, `SELECT_CATALOG_ROLE` | Data Pump backup, restore test, RMAN |
| Oracle 11g | read-only best effort | not used | `CREATE SESSION`, `SELECT_CATALOG_ROLE` | Data Pump backup, restore test, RMAN, `LOGTIME` and `REUSE_DUMPFILES` |

A family that is not in this table is also read-only. DBMON never writes on a
surprise.

## Settings

Everything is resolved from the environment. Nothing is hardcoded.

```
DBMON_ORACLE_HOME_19C=/opt/oracle/19c
DBMON_ORACLE_EXPDP_PATH_19C=/opt/oracle/19c/bin/expdp
DBMON_ORACLE_IMPDP_PATH_19C=/opt/oracle/19c/bin/impdp
DBMON_ORACLE_TNS_ADMIN=/etc/oracle/network/admin
DBMON_ORACLE_CONNECT_IDENTIFIER=
DBMON_ORACLE_DIRECTORY_OBJECT=DATA_PUMP_DIR
DBMON_ORACLE_DUMP_PATH=/u01/app/oracle/admin/ORCL/dpdump
DBMON_ORACLE_OWNERS=APP,BILLING
DBMON_ORACLE_COMPRESSION=
DBMON_ORACLE_SAMPLE_ROWS=50
DBMON_ORACLE_ALLOW_SYSDBA=0
```

- `DBMON_ORACLE_HOME_<VER>` sets `ORACLE_HOME` and puts `<home>/bin` first on
  `PATH` for every Data Pump run. `DBMON_ORACLE_EXPDP_PATH_<VER>` wins when it
  is set.
- `TNS_ADMIN` is passed to the child process. Set
  `DBMON_ORACLE_CONNECT_IDENTIFIER` to a tnsnames alias when one is used.
  Without it DBMON uses `host:port/service_name`.
- `DBMON_ORACLE_DUMP_PATH` is the local path of the Oracle DIRECTORY object.
  DBMON reads the expdp log there and packs the dump files from there. A
  backup fails with a clear message when it is empty.
- `DBMON_ORACLE_OWNERS` selects the schemas for `SCHEMAS=` and for the
  fingerprint. Empty means a full export (`FULL=Y`), which needs
  `EXP_FULL_DATABASE`. With owners set, plain `SELECT` grants are enough.
- `DBMON_ORACLE_COMPRESSION` empty, `BASIC` or `ALL`. Empty sends no
  `COMPRESSION` parameter.

## A job for Oracle

1. Register the server with engine `oracle` and version `19c`, `21c` or
   `23ai`. Use **Test connection**: it shows the server banner and stores the
   detected version on the server record.
2. Add an Oracle server with **Restore test target** ticked. A restore test
   only runs on that server, never on the source.
3. Create a job and pick the Oracle server. The job needs:
   - backup kind **Data Pump export** (or **Metadata only**),
   - a schedule and a storage destination,
   - **Parallel workers** (`PARALLEL`),
   - optional **Restore test schema** and **Restore test tablespace remap**
     (`SOURCE:TARGET`).
4. The job runs by the scheduler and by **Run now** with no other change.

## What one run records

The dump files and the expdp log are packed into one `.tar.gz`. The archive
goes through the normal destination, manifest, hash and remote-copy code. The
run row keeps the Data Pump facts as JSON in `backup_runs.details`: the client
name, the exit status, the master table name, the DIRECTORY object, the name
and byte count of every dump and log file, and the duration.

`REUSE_DUMPFILES=NO` is always sent, and the dump file name carries a
timestamp, so two runs can never overwrite each other.

## Safety

- The password is written to a 0600 parameter file, never to `argv`. The file
  is deleted after the run. No password reaches a log, a run record, an error
  message or an archive.
- A backup with a SYSDBA account is refused unless
  `DBMON_ORACLE_ALLOW_SYSDBA=1` is set on purpose.
- A restore is allowed only onto a registered scratch server.
- The restore test creates one `DBMON_V_*` schema, imports with
  `REMAP_SCHEMA`, compares the fingerprint and drops the schema in a
  `finally` block. If the drop fails, the run record says `CLEANUP FAILED`
  and the test fails.
- The fingerprint reads only. It counts objects per owner and type and hashes
  a small sample per table, ordered by the row hash, so the checksum does not
  depend on physical row order.

## Limits

Nothing in this piece was tested against a real Oracle server: no Oracle
database or client is installed in the build environment. The unit tests use a
fake `expdp` runner and a fake driver session. The opt-in integration test
(`tests/test_oracle_integration.py`) runs when `DBMON_TEST_ORACLE_DSN`,
`DBMON_TEST_ORACLE_USER` and `DBMON_TEST_ORACLE_PASSWORD` are set.
