# SQL Server support

DBMON backs up SQL Server with `sqlcmd`. The connect test, the version, the
folder check and the fingerprint are read-only queries. A backup is
`BACKUP DATABASE` or `BACKUP LOG` to a file on the server, then a
`RESTORE VERIFYONLY` of that file.

The compatibility table is in the panel, on the **Database support** page. The
panel reads it from `GET /api/sqlserver/compatibility`, so the page and this
file come from one source of truth in `app/adapters/sqlserver_compat.py`.

## Compatibility table

| Family | Backup | sqlcmd client | Least privileges | Not supported |
| --- | --- | --- | --- | --- |
| SQL Server 2016 | full, differential, log | sqlcmd from the 2016 tools or newer | `CONNECT SQL`, `BACKUP DATABASE`, `BACKUP LOG`, `db_datareader`, `CREATE DATABASE`/`DROP DATABASE` on the test server only, `EXECUTE` on `master.dbo.xp_fileexist` and `xp_create_subdir` | Always On preferred replicas, backup to URL, TDE certificate backup, point-in-time restore of a SIMPLE database, FILESTREAM outside the backup file |
| SQL Server 2017 | same | sqlcmd from the 2017 tools or newer | same | same |
| SQL Server 2019 | same | sqlcmd from the 2019 tools or newer | same | same |
| SQL Server 2022 | same | sqlcmd from the 2022 tools or newer | same | same |
| SQL Server 2014 and 2012 | read-only best effort | not used | `CONNECT SQL`, `db_datareader` | backup, differential, log, restore test |

A version that is not in this table is read-only. DBMON never writes on a
surprise.

## Settings

```
DBMON_MSSQL_SQLCMD_PATH=/opt/mssql-tools18/bin/sqlcmd
DBMON_MSSQL_LOCAL_ROOT=
DBMON_MSSQL_MIN_FREE_MB=512
```

- `DBMON_MSSQL_SQLCMD_PATH` is the `sqlcmd` binary. A **Tool path** on the
  server row wins. When neither is set, DBMON looks on `PATH`. A missing
  binary fails with a message that names `sqlcmd` and this setting.
- `DBMON_MSSQL_LOCAL_ROOT` is a folder on the DBMON host that holds the same
  files as the job backup folder, for example a mounted share. Empty means
  DBMON reads the backup file from the job folder path itself, which works
  when DBMON runs on Windows or the share is mounted at the same path.
- `DBMON_MSSQL_MIN_FREE_MB` is the free space below which the folder check
  fails.

## Backup kinds

The job form shows each kind with what it does and how the chain closes.

- **Full** (`BACKUP DATABASE ... WITH CHECKSUM`): the whole database in one
  file. It starts a new chain and closes every older differential and log
  chain.
- **Differential** (`BACKUP DATABASE ... WITH DIFFERENTIAL`): every page that
  changed since the last full backup. It needs a full backup as its parent,
  and the chain closes at the next full backup.
- **Transaction log** (`BACKUP LOG ... WITH CHECKSUM`): every log record since
  the last log backup. It needs a full backup and the FULL or BULK_LOGGED
  recovery model, and the log chain must stay unbroken: no log backup may be
  skipped.

A differential or a log job needs a parent full job on the same server, and
the existing chain rules refuse the run until that parent has one successful
run. The parent must be kept at least as long as the chain piece.

## Backup location on the target server

The job has one required field, the **backup folder on the server**, for
example `D:\Backups\DBMON`, and one optional file-name prefix. The file name
is `dbmon_<prefix>_<stamp>.bak` for a full or differential backup and
`.trn` for a log backup. The folder is stored in the job column
`oracle_directory`, which keeps its old name from the Oracle piece.

### Check location

The **Check location** button and the same check before every run do this
through `sqlcmd`:

1. `xp_fileexist` on the folder: it exists and it is a folder;
2. `xp_create_subdir` on a small `dbmon_probe` subfolder: the SQL Server
   service account can write there. When the probe folder already exists,
   write access was proven by an earlier check. The empty probe folder is
   left in place on purpose;
3. `xp_fixeddrives`: the free space of the drive that holds the folder.

A failure is one plain English sentence, for example "The folder
D:\Backups\DBMON does not exist on the SQL Server, so create it or pick
another one." A failed check before a run fails the run with that same
sentence in the run record, before `BACKUP` starts.

## What one run records

The run row keeps these facts as JSON in `backup_runs.details`: the sqlcmd
name, the kind, the folder, the file path on the server, whether compression
was used, the edition, the `RESTORE VERIFYONLY` result, the last
`STATS = 10` percentage and the duration. The backup file is copied into the
DBMON work directory, then the normal storage, manifest, hash and remote-copy
code runs.

## Restore test

The run test restores the newest backup to a scratch database on the **same
server**:

1. the artifact is copied back to the job backup folder;
2. `RESTORE FILELISTONLY` gives every data and log file;
3. `RESTORE DATABASE [dbmon_verify_...] ... WITH REPLACE` runs with one
   `MOVE` clause for every data and log file;
4. the fingerprint of the scratch database is compared with the manifest;
5. the scratch database is dropped in a `finally` block.

If the drop fails, the run record says `CLEANUP FAILED: ...` and the test
fails, the same as Oracle.

## Safety

- The password goes into `SQLCMDPASSWORD` for the child process. It never
  enters `argv`, a log line, a run record, an error message or an archive.
  A test scans argv, the artifact and the error text for it.
- A restore is allowed only onto a registered scratch server, and the SQL
  Server adapter only restores into a database name that starts with
  `dbmon_verify_`.
- The fingerprint reads only. It counts tables and objects and takes
  `CHECKSUM_AGG(BINARY_CHECKSUM(*))` over the first 50 rows of each table.
- Windows path values are checked before use: an absolute drive path or a
  UNC share, and no character that Windows rejects.

## Limits

Nothing in this piece was tested against a real SQL Server: no SQL Server and
no `sqlcmd` is installed in the build environment. The unit tests use a fake
`sqlcmd` runner that answers each statement and writes the backup file.

The following needs a real server to confirm:

- the exact `xp_fileexist`, `xp_create_subdir` and `xp_fixeddrives` output;
- the `COMPRESSION` support of the installed edition;
- the real `RESTORE VERIFYONLY`, `RESTORE FILELISTONLY`, `MOVE` and
  `DROP DATABASE` behaviour;
- a real encrypted connection and a real service-account folder ACL.
