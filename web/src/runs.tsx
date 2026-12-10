import { useEffect, useState } from "react";
import {
  fetchRunHealth,
  fetchRuns,
  restoreTestRun,
  type RestoreTestResult,
  type Run,
  type RunHealth,
} from "./api";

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

function RestoreCell({
  stored,
  result,
  busy,
}: {
  stored: string | null;
  result: RestoreTestResult | null;
  busy: boolean;
}) {
  if (busy) {
    return <span className="row-meta">restoring…</span>;
  }
  const status = result?.status ?? stored;
  if (!status) {
    return <span className="row-meta">not tested</span>;
  }
  const detail = result?.detail ?? (status === "passed" ? "tables match" : status);
  return (
    <span className="chips">
      <span className={stateClass(status === "passed" ? "ok" : status)}>{status}</span>
      <span className="row-meta">{detail}</span>
    </span>
  );
}

export function RunsPanel() {
  const [runs, setRuns] = useState<Run[]>([]);
  const [health, setHealth] = useState<Record<number, RunHealth>>({});
  const [errors, setErrors] = useState<Record<number, string>>({});
  const [busyId, setBusyId] = useState<number | null>(null);
  const [restoringId, setRestoringId] = useState<number | null>(null);
  const [restores, setRestores] = useState<Record<number, RestoreTestResult>>({});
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

  const restore = async (run: Run) => {
    const ok = window.confirm(
      `Restore run ${run.id} into a temporary database on its server and compare it?`,
    );
    if (!ok) {
      return;
    }
    setRestoringId(run.id);
    try {
      const result = await restoreTestRun(run.id);
      setRestores((current) => ({ ...current, [run.id]: result }));
    } catch (failure) {
      setRestores((current) => ({
        ...current,
        [run.id]: {
          status: "failed",
          detail: failure instanceof Error ? failure.message : String(failure),
          tables_checked: 0,
          problems: [],
        },
      }));
    } finally {
      setRestoringId(null);
    }
  };

  return (
    <section className="panel">
      <div className="panel-head">
        <h3>Recent runs</h3>
      </div>
      <p className="panel-hint">
        Check copies reads the stored files. Restore test loads one run into a temporary database on its server, compares it with the backup fingerprint and drops it again.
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
                <th>Restore test</th>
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
                    <RestoreCell
                      stored={run.restore_test_status}
                      result={restores[run.id] ?? null}
                      busy={restoringId === run.id}
                    />
                  </td>
                  <td>
                    <button className="ghost" onClick={() => void check(run)}>
                      Check copies
                    </button>
                    <button
                      className="ghost"
                      onClick={() => void restore(run)}
                      disabled={restoringId === run.id}
                    >
                      {restoringId === run.id ? "Restoring…" : "Restore test"}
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
