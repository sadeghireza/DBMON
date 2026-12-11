import { useEffect, useState } from "react";
import {
  fetchMongoCompatibility,
  fetchMysqlCompatibility,
  fetchOracleCompatibility,
  fetchSqlServerCompatibility,
  type MongoCompatibilityRow,
  type MysqlCompatibilityRow,
  type OracleCompatibilityRow,
  type SqlServerCompatibilityRow,
} from "./api";

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function Pill({ support }: { support: string }) {
  const ok = support === "supported";
  return (
    <span className={ok ? "pill ok" : "pill warn"}>
      {ok ? "backup and restore" : support === "read-only" ? "read-only" : "not in the table"}
    </span>
  );
}

function OracleTable({ rows }: { rows: OracleCompatibilityRow[] }) {
  return (
    <ul className="rows">
      {rows.map((row) => (
        <li key={row.family} className="row">
          <div className="row-main">
            <div className="row-title">
              <strong>{row.label}</strong>
              <Pill support={row.support} />
            </div>
            <p className="row-meta">
              <strong>Data Pump client:</strong> {row.datapump_client}
            </p>
            <p className="row-meta">
              <strong>Least privileges:</strong> {row.min_privileges.join("; ")}
            </p>
            <p className="row-meta">
              <strong>Not supported:</strong> {row.not_supported.join("; ")}
            </p>
            {row.dump_parameters.length > 0 && (
              <p className="row-meta mono">expdp parameters: {row.dump_parameters.join(", ")}</p>
            )}
          </div>
        </li>
      ))}
    </ul>
  );
}

function SqlServerTable({ rows }: { rows: SqlServerCompatibilityRow[] }) {
  return (
    <ul className="rows">
      {rows.map((row) => (
        <li key={row.family} className="row">
          <div className="row-main">
            <div className="row-title">
              <strong>{row.label}</strong>
              <Pill support={row.support} />
            </div>
            <p className="row-meta">
              <strong>sqlcmd client:</strong> {row.sqlcmd_client}
            </p>
            <p className="row-meta">
              <strong>Backup kinds:</strong>{" "}
              {row.backup_kinds.length > 0 ? row.backup_kinds.join("; ") : "none"}
            </p>
            <p className="row-meta">
              <strong>Least privileges:</strong> {row.min_privileges.join("; ")}
            </p>
            <p className="row-meta">
              <strong>Not supported:</strong> {row.not_supported.join("; ")}
            </p>
          </div>
        </li>
      ))}
    </ul>
  );
}

function MysqlTable({ rows }: { rows: MysqlCompatibilityRow[] }) {
  return (
    <ul className="rows">
      {rows.map((row) => (
        <li key={row.family} className="row">
          <div className="row-main">
            <div className="row-title">
              <strong>{row.label}</strong>
              <Pill support={row.support} />
            </div>
            <p className="row-meta">
              <strong>Client tools:</strong> {row.client}
            </p>
            <p className="row-meta">
              <strong>Backup kinds:</strong>{" "}
              {row.backup_kinds.length > 0 ? row.backup_kinds.join("; ") : "none"}
            </p>
            <p className="row-meta">
              <strong>Least privileges:</strong> {row.min_privileges.join("; ")}
            </p>
            <p className="row-meta">
              <strong>Not supported:</strong> {row.not_supported.join("; ")}
            </p>
          </div>
        </li>
      ))}
    </ul>
  );
}

function MongoTable({ rows }: { rows: MongoCompatibilityRow[] }) {
  return (
    <ul className="rows">
      {rows.map((row) => (
        <li key={row.family} className="row">
          <div className="row-main">
            <div className="row-title">
              <strong>{row.label}</strong>
              <Pill support={row.support} />
            </div>
            <p className="row-meta">
              <strong>Tools:</strong> {row.tools}
            </p>
            <p className="row-meta">
              <strong>Backup kinds:</strong>{" "}
              {row.backup_kinds.length > 0 ? row.backup_kinds.join("; ") : "none"}
            </p>
            <p className="row-meta">
              <strong>Least privileges:</strong> {row.min_privileges.join("; ")}
            </p>
            <p className="row-meta">
              <strong>Not supported:</strong> {row.not_supported.join("; ")}
            </p>
          </div>
        </li>
      ))}
    </ul>
  );
}

export function OracleSupportView() {
  const [oracle, setOracle] = useState<OracleCompatibilityRow[]>([]);
  const [mssql, setMssql] = useState<SqlServerCompatibilityRow[]>([]);
  const [mysql, setMysql] = useState<MysqlCompatibilityRow[]>([]);
  const [mongo, setMongo] = useState<MongoCompatibilityRow[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetchOracleCompatibility()
      .then(setOracle)
      .catch((reason: unknown) => setError(messageOf(reason)));
    fetchSqlServerCompatibility()
      .then(setMssql)
      .catch((reason: unknown) => setError(messageOf(reason)));
    fetchMysqlCompatibility()
      .then(setMysql)
      .catch((reason: unknown) => setError(messageOf(reason)));
    fetchMongoCompatibility()
      .then(setMongo)
      .catch((reason: unknown) => setError(messageOf(reason)));
  }, []);

  return (
    <div className="stack">
      <section className="panel">
        <div className="panel-head">
          <h3>Oracle compatibility</h3>
          <span className="pill quiet">read-only page</span>
        </div>
        <p className="panel-hint">
          Every Oracle family DBMON knows, the Data Pump client to install, the least privilege
          set and what is not supported. DBMON detects the version on a connect test and stores it
          on the server.
        </p>
        {error && <p className="error">{error}</p>}
        {oracle.length === 0 && !error ? (
          <p className="empty">Loading the compatibility table…</p>
        ) : (
          <OracleTable rows={oracle} />
        )}
      </section>
      <section className="panel">
        <div className="panel-head">
          <h3>SQL Server compatibility</h3>
          <span className="pill quiet">read-only page</span>
        </div>
        <p className="panel-hint">
          Every SQL Server family DBMON knows, the sqlcmd client to install, the least privilege
          set and what is not supported. Full, differential and transaction log backups use
          BACKUP DATABASE and BACKUP LOG, and each file is checked with RESTORE VERIFYONLY.
        </p>
        {mssql.length === 0 && !error ? (
          <p className="empty">Loading the compatibility table…</p>
        ) : (
          <SqlServerTable rows={mssql} />
        )}
      </section>
      <section className="panel">
        <div className="panel-head">
          <h3>MySQL and MariaDB compatibility</h3>
          <span className="pill quiet">read-only page</span>
        </div>
        <p className="panel-hint">
          Every MySQL and MariaDB family DBMON knows, the client tools to install, the least
          privilege set and what is not supported. A full backup is a mysqldump file; a
          point-in-time backup copies the newest binary logs and records the position. There is no
          differential backup in MySQL or MariaDB.
        </p>
        {mysql.length === 0 && !error ? (
          <p className="empty">Loading the compatibility table…</p>
        ) : (
          <MysqlTable rows={mysql} />
        )}
      </section>
      <section className="panel">
        <div className="panel-head">
          <h3>MongoDB compatibility</h3>
          <span className="pill quiet">read-only page</span>
        </div>
        <p className="panel-hint">
          Every MongoDB family DBMON knows, the tools to install, the least privilege set and
          what is not supported. A full backup is a gzip archive from mongodump, with --oplog on a
          replica set. A point-in-time backup copies the oplog window. There is no differential
          backup in MongoDB.
        </p>
        {mongo.length === 0 && !error ? (
          <p className="empty">Loading the compatibility table…</p>
        ) : (
          <MongoTable rows={mongo} />
        )}
      </section>
    </div>
  );
}
