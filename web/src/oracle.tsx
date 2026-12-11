import { useEffect, useState } from "react";
import { fetchOracleCompatibility, type OracleCompatibilityRow } from "./api";

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function OracleSupportView() {
  const [rows, setRows] = useState<OracleCompatibilityRow[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetchOracleCompatibility()
      .then(setRows)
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
        {rows.length === 0 && !error ? (
          <p className="empty">Loading the compatibility table…</p>
        ) : (
          <ul className="rows">
            {rows.map((row) => (
              <li key={row.family} className="row">
                <div className="row-main">
                  <div className="row-title">
                    <strong>{row.label}</strong>
                    <span className={row.support === "supported" ? "pill ok" : "pill warn"}>
                      {row.support === "supported" ? "backup and restore" : "read-only"}
                    </span>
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
                    <p className="row-meta mono">
                      expdp parameters: {row.dump_parameters.join(", ")}
                    </p>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
