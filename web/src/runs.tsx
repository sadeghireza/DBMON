import { useEffect, useState } from "react";
import {
  fetchRun,
  fetchRunHealth,
  fetchRuns,
  restoreTestRun,
  setArtifactHold,
  type RestoreTestResult,
  type Run,
  type RunDetail,
  type RunHealth,
} from "./api";
import { formatBytes } from "./format";
import { useRole } from "./roles";
import { StatusChip } from "./ui";

function stateClass(state: string): string {
  if (state === "ok") {
    return "chip ok";
  }
  if (state === "not set" || state === "missing") {
    return "chip warn";
  }
  return "chip bad";
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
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

function DetailRow({ label, value }: { label: string; value: string }) {
  return (
    <p className="row-meta">
      <strong>{label}:</strong> <span className="mono">{value}</span>
    </p>
  );
}

function RunDetailPanel({ run, error }: { run: RunDetail | null; error: string | null }) {
  return (
    <section className="panel">
      <div className="panel-head">
        <h3>Run detail</h3>
      </div>
      {error && <p className="error">{error}</p>}
      {!run && !error && <p className="empty">Choose a run to see its manifest.</p>}
      {run && (
        <div className="stack">
          <div>
            <p className="row-title">
              <strong>Run {run.id}</strong>
              <StatusChip status={run.status} />
            </p>
            <DetailRow label="Job" value={run.job_name || String(run.job_id)} />
            <DetailRow label="Started" value={new Date(run.started_at).toLocaleString("en-GB")} />
            <DetailRow
              label="Finished"
              value={run.finished_at ? new Date(run.finished_at).toLocaleString("en-GB") : "—"}
            />
            <DetailRow label="Size" value={formatBytes(run.size_bytes)} />
            <DetailRow label="Remote copy" value={run.remote_status} />
            <DetailRow label="Restore test" value={run.restore_test_status ?? "not tested"} />
            <DetailRow label="Artifact" value={run.artifact_path ?? "—"} />
            <DetailRow
              label="Legal hold"
              value={
                run.held
                  ? `set by ${run.held_by || "unknown"}${
                      run.held_at ? ` on ${new Date(run.held_at).toLocaleString("en-GB")}` : ""
                    }`
                  : "not held"
              }
            />
            <DetailRow label="SHA-256" value={run.sha256 ?? "—"} />
            {run.error && <p className="error">{run.error}</p>}
          </div>
          <div>
            <h3>Manifest</h3>
            {run.manifest_error && <p className="field-error">{run.manifest_error}</p>}
            {run.manifest ? (
              <>
                <DetailRow label="File" value={run.manifest.artifact_name} />
                <DetailRow
                  label="Engine"
                  value={`${run.manifest.engine} ${run.manifest.engine_version}`}
                />
                <DetailRow label="Tool" value={run.manifest.tool_version} />
                <DetailRow label="Bytes" value={String(run.manifest.size_bytes)} />
                <DetailRow label="SHA-256" value={run.manifest.sha256} />
                <DetailRow label="Destination" value={run.manifest.destination} />
                <DetailRow
                  label="Fingerprint tables"
                  value={
                    run.manifest.fingerprint_tables === null
                      ? "not recorded"
                      : String(run.manifest.fingerprint_tables)
                  }
                />
                <DetailRow
                  label="Restore test in manifest"
                  value={run.manifest.restore_test_status ?? "not recorded"}
                />
              </>
            ) : (
              !run.manifest_error && <p className="empty">No manifest summary.</p>
            )}
          </div>
        </div>
      )}
    </section>
  );
}

export function RunsPanel({
  initialRunId,
  onRunOpened,
}: {
  initialRunId?: number | null;
  onRunOpened?: () => void;
} = {}) {
  const { can } = useRole();
  const [runs, setRuns] = useState<Run[]>([]);
  const [health, setHealth] = useState<Record<number, RunHealth>>({});
  const [errors, setErrors] = useState<Record<number, string>>({});
  const [busyId, setBusyId] = useState<number | null>(null);
  const [restoringId, setRestoringId] = useState<number | null>(null);
  const [restores, setRestores] = useState<Record<number, RestoreTestResult>>({});
  const [holdingId, setHoldingId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);

  useEffect(() => {
    fetchRuns()
      .then(setRuns)
      .catch((reason: unknown) => setError(messageOf(reason)));
  }, []);

  useEffect(() => {
    if (!initialRunId) {
      return;
    }
    setDetailError(null);
    fetchRun(initialRunId)
      .then(setDetail)
      .catch((failure: unknown) => {
        setDetail(null);
        setDetailError(messageOf(failure));
      });
    onRunOpened?.();
  }, [initialRunId, onRunOpened]);

  const open = async (run: Run) => {
    setDetailError(null);
    try {
      setDetail(await fetchRun(run.id));
    } catch (failure) {
      setDetail(null);
      setDetailError(messageOf(failure));
    }
  };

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
      setErrors((current) => ({ ...current, [run.id]: messageOf(failure) }));
    } finally {
      setBusyId(null);
    }
  };

  const toggleHold = async (run: Run) => {
    setHoldingId(run.id);
    setError(null);
    try {
      await setArtifactHold(run.id, !run.held);
      setRuns(await fetchRuns());
      if (detail?.id === run.id) {
        setDetail(await fetchRun(run.id));
      }
    } catch (failure) {
      setError(messageOf(failure));
    } finally {
      setHoldingId(null);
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
          detail: messageOf(failure),
          tables_checked: 0,
          problems: [],
        },
      }));
    } finally {
      setRestoringId(null);
    }
  };

  return (
    <div className={detail || detailError ? "layout" : "layout single"}>
      <section className="panel">
        <div className="panel-head">
          <h3>Recent runs</h3>
        </div>
        <p className="panel-hint">
          Check copies reads the stored files. Restore test loads one run into a temporary
          database on its server, compares it with the backup fingerprint and drops it again.
        </p>
        {error && <p className="error">{error}</p>}
        {runs.length === 0 ? (
          <p className="empty">
            No backup runs yet. Open Jobs and use Run now, or wait for a schedule.
          </p>
        ) : (
          <div className="table-wrap">
            <table className="runs-table">
              <thead>
                <tr>
                  <th>Run</th>
                  <th>Job</th>
                  <th>Status</th>
                  <th>Started</th>
                  <th>Size</th>
                  <th>Remote</th>
                  <th>Legal hold</th>
                  <th>Restore test</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {runs.map((run) => (
                  <tr key={run.id}>
                    <td className="mono">{run.id}</td>
                    <td>{run.job_name || run.job_id}</td>
                    <td>
                      <StatusChip status={run.status} />
                    </td>
                    <td>{new Date(run.started_at).toLocaleString("en-GB")}</td>
                    <td>{formatBytes(run.size_bytes)}</td>
                    <td>
                      <Copies
                        health={health[run.id] ?? null}
                        error={errors[run.id] ?? null}
                        busy={busyId === run.id}
                      />
                    </td>
                    <td>
                      {run.held ? (
                        <span className="chips">
                          <span className="chip warn">held</span>
                          <span className="row-meta">
                            {run.held_by || "unknown"}
                            {run.held_at
                              ? ` · ${new Date(run.held_at).toLocaleDateString("en-GB")}`
                              : ""}
                          </span>
                        </span>
                      ) : (
                        <span className="row-meta">free</span>
                      )}
                      {run.agent_cleanup === "pending" && (
                        <span className="chip warn">agent-side pending</span>
                      )}
                    </td>
                    <td>
                      <RestoreCell
                        stored={run.restore_test_status}
                        result={restores[run.id] ?? null}
                        busy={restoringId === run.id}
                      />
                    </td>
                    <td>
                      <button className="ghost" onClick={() => void open(run)}>
                        Open
                      </button>
                      <button className="ghost" onClick={() => void check(run)}>
                        Check copies
                      </button>
                      {can("manage") && (
                        <>
                          <button
                            className="ghost"
                            onClick={() => void toggleHold(run)}
                            disabled={holdingId === run.id}
                          >
                            {run.held ? "Release hold" : "Hold"}
                          </button>
                          <button
                            className="ghost"
                            onClick={() => void restore(run)}
                            disabled={restoringId === run.id}
                          >
                            {restoringId === run.id ? "Restoring…" : "Restore test"}
                          </button>
                        </>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
      {(detail || detailError) && <RunDetailPanel run={detail} error={detailError} />}
    </div>
  );
}
