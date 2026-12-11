import { useEffect, useState } from "react";
import { fetchArtifacts, setArtifactHold, type Artifact } from "./api";
import { useRole } from "./roles";
import { formatBytes, formatTime } from "./format";
import { EmptyState, StatusChip } from "./ui";

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function ArtifactsView() {
  const { can } = useRole();
  const [rows, setRows] = useState<Artifact[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<number | null>(null);

  const load = () => {
    fetchArtifacts()
      .then(setRows)
      .catch((reason: unknown) => setError(messageOf(reason)));
  };

  useEffect(load, []);

  const toggleHold = async (row: Artifact) => {
    setBusy(row.run_id);
    setError(null);
    try {
      await setArtifactHold(row.run_id, !row.held);
      load();
    } catch (failure) {
      setError(messageOf(failure));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="stack">
      <section className="panel">
        <div className="panel-head">
          <div>
            <h3>Artifact inventory</h3>
            <p className="panel-hint">
              Every stored file. Legal hold pins one run, so no retention rule can delete it.
            </p>
          </div>
        </div>
        {error && <p className="error">{error}</p>}
        {rows.length === 0 ? (
          <EmptyState>No artifact is stored yet. Run a job to create the first one.</EmptyState>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Job</th>
                  <th>Kind</th>
                  <th>Chain</th>
                  <th>State</th>
                  <th>Size</th>
                  <th>SHA-256</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={row.run_id}>
                    <td className="mono">{formatTime(row.created_at)}</td>
                    <td>{row.job_name || `job ${row.job_id}`}</td>
                    <td className="mono">{row.backup_kind}</td>
                    <td>{row.chain_job || "—"}</td>
                    <td>
                      <StatusChip status={row.state} />
                    </td>
                    <td className="mono">{formatBytes(row.size_bytes)}</td>
                    <td className="mono">{row.sha256 ? `${row.sha256.slice(0, 12)}…` : "—"}</td>
                    <td className="row-actions">
                      {row.artifact_path && row.state !== "expired" ? (
                        <a className="link" href={`/api/artifacts/${row.run_id}/download`}>
                          Download
                        </a>
                      ) : (
                        <span className="row-sub">no file</span>
                      )}
                      {can("manage") && (
                      <button
                        className="ghost"
                        disabled={busy === row.run_id || row.state === "expired"}
                        onClick={() => void toggleHold(row)}
                      >
                        {row.held ? "Release hold" : "Hold"}
                      </button>
                      )}
                      {row.held && (
                        <span className="row-sub">
                          {row.held_by || "unknown"}
                          {row.held_at
                            ? ` · ${new Date(row.held_at).toLocaleDateString("en-GB")}`
                            : ""}
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
