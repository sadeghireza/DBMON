# MySQL and MariaDB

DBMON backs up MySQL 5.7, MySQL 8.0, MySQL 8.4 and MariaDB 10.x with the
MySQL client tools on the DBMON host. The backup user is a normal database
account with a small, fixed privilege set.

## What a backup is

| Kind | What DBMON runs | Result |
| --- | --- | --- |
| `full` | `mysqldump --single-transaction --routines --triggers --events --set-gtid-purged=OFF` | One `.sql` file in the job's dump folder, then copied into the artifact store. |
| `differential` | nothing | Refused: MySQL and MariaDB have no differential backup. Use the binary log kind. |
| `transaction_log` | `FLUSH BINARY LOGS`, then `mysqlbinlog --read-from-remote-server --raw` for the newest log files | The log files in the job's dump folder, packed into a `.tar.gz`, with the position and GTID written in the run details. |

`--set-gtid-purged=OFF` is a MySQL option only, so DBMON drops it for MariaDB.
A MariaDB dump therefore fails on GTID state if the source has GTIDs; the dump
itself is still consistent because of `--single-transaction`.

A binary log run needs `log_bin=ON`. When it is off, DBMON refuses with one
sentence that names the setting. It also needs the job's full parent, so the
replay has a starting point.

## The backup user

Create one account per server. It needs no `SUPER`, no `FILE` and no
`PROCESS`:

```sql
CREATE USER 'dbmon'@'10.0.0.%' IDENTIFIED BY 'change-me';
GRANT SELECT, LOCK TABLES, SHOW VIEW, TRIGGER, EVENT
  ON app.* TO 'dbmon'@'10.0.0.%';
GRANT RELOAD, REPLICATION CLIENT ON *.* TO 'dbmon'@'10.0.0.%';
```

| Privilege | Why |
| --- | --- |
| `SELECT` | reads the rows |
| `LOCK TABLES` | `mysqldump` takes the read locks it needs |
| `SHOW VIEW` | view definitions |
| `TRIGGER` | trigger definitions |
| `EVENT` | event definitions (`--events`) |
| `RELOAD` | `FLUSH BINARY LOGS` |
| `REPLICATION CLIENT` | `SHOW MASTER STATUS` and `SHOW BINARY LOGS` |

For a restore test on a scratch server the account also needs `CREATE` and
`DROP` on that server, because DBMON creates and drops `dbmon_verify_<hex>`.
Never grant those on production.

The password goes into the child process environment as `MYSQL_PWD`. It is not
in `argv`, not in a run detail, not in an artifact and not in an error message.
DBMON redacts it from any client output before the text reaches a run record.

## Restore

1. Pick the full run in the panel and run **restore test**. DBMON creates
   `dbmon_verify_<hex>` on the same server, loads the dump with
   `mysql --database=dbmon_verify_<hex> -e "source <dump>"`, compares the table
   fingerprint and drops the scratch database in `finally`. If the drop fails,
   the run says `CLEANUP FAILED: ...` and the database must be dropped by hand.
2. For a real restore, create an empty database on the target and load the
   newest full dump:

   ```sh
   mysql --defaults-extra-file=/root/.my.cnf -e "CREATE DATABASE app"
   mysql --defaults-extra-file=/root/.my.cnf app < dbmon_full_20260101T020000.sql
   ```

3. Replay the binary logs from the full dump position up to the position in
   the log run:

   ```sh
   mysqlbinlog --start-position=<full position> \
     --stop-position=<log run position> \
     binlog.000042 binlog.000043 | mysql --defaults-extra-file=/root/.my.cnf app
   ```

   With GTIDs, use `--start-position` only for the first file and let the GTID
   auto-skip handle the rest, or use `--include-gtids`.

## Limits

- A differential backup does not exist. The kind is refused on purpose.
- A full dump is logical and single-threaded. A large InnoDB database takes
  the same time as `mysqldump` takes.
- MyISAM tables can change during `mysqldump --single-transaction`; the dump
  is then not a point-in-time image.
- The binary log copy is only as good as `log_bin` plus `expire_logs_days` /
  `binlog_expire_logs_seconds`. A purge removes history that no backup holds.
- DBMON does not copy encrypted InnoDB tablespace keys or the keyring, so an
  encrypted table needs the same keyring on the restore target.
- DBMON does not use XtraBackup or mariabackup, so there is no physical backup.
- The dump folder is local to the DBMON host. A remote agent cannot write a
  local path for another host.

## Configuration

```env
DBMON_MYSQL_CLIENT_PATH=/usr/bin/mysql
DBMON_MYSQL_DUMP_PATH=/usr/bin/mysqldump
DBMON_MYSQL_BINLOG_PATH=/usr/bin/mysqlbinlog
DBMON_MYSQL_MIN_FREE_MB=512
```

Each server row can also carry an exact `mysql` path, like `sqlcmd` for SQL
Server. Empty paths fall back to `PATH`.
