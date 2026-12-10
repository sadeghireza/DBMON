import { useEffect, useState } from "react";
import { fetchRunHealth, fetchRuns, type Run, type RunHealth } from "./api";

function stateClass(state: string): string {
  if (state === "ok") {
    return "chip ok";
  }
  if (state === "not set" || state === "missing") {
    return "chip warn";
  }
  return "chip bad";
}

function Copies({
  health,
  error,
  busy,
}: {
  health: RunHealth | null;
  error: string | null;
  busy: boolean;
}) {
  if (busy) {
    return <span className="row-meta">checking…</span>;
  }
  if (error) {
    return <span className="field-error">{error}</span>;
  }
  if (!health) {
    return <span className="row-meta">not checked</span>;
  }
  return (
    <span className="chips">
      <span className={stateClass(health.local)}>local {health.local}</span>
      <span className={stateClass(health.remote)}>remote {health.remote}</span>
      <span className={stateClass(health.manifest)}>manifest {health.manifest}</span>
    </span>
  );
}

export function RunsPanel() {
  const [runs, setRuns] = useState<Run[]>([]);
  const [health, setHealth] = useState<Record<number, RunHealth>>({});
  const [errors, setErrors] = useState<Record<number, string>>({});
  const [busyId, setBusyId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetchRuns()
      .then(setRuns)
      .catch((reason: unknown) => setError(String(reason)));
  }, []);

  const check = async (run: Run) => {
    setBusyId(run.id);
    setErrors((current) => {
      const next = { ...current };
      delete next[run.id];
      return next;
    });
    try {
      const result = await fetchRunHealth(run.id);
      setHealth((current) => ({ ...current, [run.id]: result }));
    } catch (failure) {
      setErrors((current) => ({
        ...current,
        [run.id]: failure instanceof Error ? failure.message : String(failure),
      }));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <section className="panel">
      <div className="panel-head">
        <h3>Recent runs</h3>
      </div>
      <p className="panel-hint">
        Check copies reads the stored files: the local artifact, its manifest and the remote copy.
      </p>
      {error && <p className="error">{error}</p>}
      {runs.length === 0 ? (
        <p className="empty">No backup runs yet.</p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Run</th>
                <th>Status</th>
                <th>Started</th>
                <th>Size</th>
                <th>Copies</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {runs.map((run) => (
                <tr key={run.id}>
                  <td className="mono">{run.id}</td>
                  <td>
                    <span className={`status ${run.status}`}>{run.status}</span>
                  </td>
                  <td>{new Date(run.started_at).toLocaleString()}</td>
                  <td>{run.size_bytes ? `${Math.round(run.size_bytes / 1024)} KiB` : "—"}</td>
                  <td>
                    <Copies
                      health={health[run.id] ?? null}
                      error={errors[run.id] ?? null}
                      busy={busyId === run.id}
                    />
                  </td>
                  <td>
                    <button className="ghost" onClick={() => void check(run)}>
                      Check copies
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
