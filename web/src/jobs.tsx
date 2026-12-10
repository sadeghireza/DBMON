import { useEffect, useState, type ReactNode } from "react";
import {
  ApiError,
  createJob,
  deleteJob,
  fetchAgents,
  fetchDestinations,
  fetchJobs,
  fetchSchedulePreview,
  fetchServers,
  runJobNow,
  updateJob,
  type Agent,
  type Destination,
  type Job,
  type JobInput,
  type Server,
} from "./api";

type Editor<T> = { mode: "closed" } | { mode: "new" } | { mode: "edit"; row: T };

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function fieldErrorsOf(error: unknown): Record<string, string> {
  return error instanceof ApiError ? error.fieldErrors : { form: messageOf(error) };
}

function Field({
  label,
  hint,
  error,
  wide,
  children,
}: {
  label: string;
  hint?: string;
  error?: string;
  wide?: boolean;
  children: ReactNode;
}) {
  return (
    <div className={wide ? "field wide" : "field"}>
      <label>
        <span className="label">{label}</span>
        {children}
        {hint && <span className="hint">{hint}</span>}
        {error && <span className="field-error">{error}</span>}
      </label>
    </div>
  );
}

interface JobFormState {
  name: string;
  server_id: string;
  agent_id: string;
  schedule_cron: string;
  timezone: string;
  storage_target: string;
  remote_destination_id: string;
  retention_days: string;
  retention_copies: string;
  enabled: boolean;
}

function emptyJob(servers: Server[], destinations: Destination[]): JobFormState {
  return {
    name: "",
    server_id: servers[0] ? String(servers[0].id) : "",
    agent_id: "",
    schedule_cron: "0 2 * * *",
    timezone: "Asia/Tehran",
    storage_target: destinations.find((row) => row.kind === "local")?.path ?? "",
    remote_destination_id: "",
    retention_days: "30",
    retention_copies: "7",
    enabled: true,
  };
}

function jobFormState(row: Job): JobFormState {
  return {
    name: row.name,
    server_id: String(row.server_id),
    agent_id: row.agent_id ? String(row.agent_id) : "",
    schedule_cron: row.schedule_cron,
    timezone: row.timezone,
    storage_target: row.storage_target,
    remote_destination_id: row.remote_destination_id ? String(row.remote_destination_id) : "",
    retention_days: String(row.retention_days),
    retention_copies: String(row.retention_copies),
    enabled: row.enabled,
  };
}

function toJobInput(form: JobFormState, original: Job | null): JobInput {
  return {
    name: form.name.trim(),
    server_id: Number(form.server_id),
    agent_id: form.agent_id ? Number(form.agent_id) : null,
    schedule_cron: form.schedule_cron.trim(),
    timezone: form.timezone.trim(),
    storage_target: form.storage_target.trim(),
    remote_destination_id: form.remote_destination_id
      ? Number(form.remote_destination_id)
      : null,
    retention_days: Number(form.retention_days),
    retention_copies: Number(form.retention_copies),
    keep_daily: original?.keep_daily ?? 7,
    keep_weekly: original?.keep_weekly ?? 4,
    keep_monthly: original?.keep_monthly ?? 12,
    enabled: form.enabled,
  };
}

function formatRun(moment: string, timezone: string): string {
  return new Date(moment).toLocaleString(undefined, {
    timeZone: timezone,
    weekday: "short",
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function JobEditor({
  editor,
  servers,
  destinations,
  agents,
  onClose,
  onSaved,
}: {
  editor: Editor<Job>;
  servers: Server[];
  destinations: Destination[];
  agents: Agent[];
  onClose: () => void;
  onSaved: () => void;
}) {
  const row = editor.mode === "edit" ? editor.row : null;
  const [form, setForm] = useState<JobFormState>(
    row ? jobFormState(row) : emptyJob(servers, destinations),
  );
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [preview, setPreview] = useState<string[]>([]);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setForm(row ? jobFormState(row) : emptyJob(servers, destinations));
    setErrors({});
  }, [row, servers, destinations]);

  useEffect(() => {
    const cron = form.schedule_cron.trim();
    const timezone = form.timezone.trim();
    if (!cron || !timezone) {
      setPreview([]);
      setPreviewError(null);
      return;
    }
    const timer = window.setTimeout(() => {
      fetchSchedulePreview(cron, timezone)
        .then((result) => {
          setPreview(result.next_runs);
          setPreviewError(null);
        })
        .catch((error: unknown) => {
          setPreview([]);
          setPreviewError(messageOf(error));
        });
    }, 400);
    return () => window.clearTimeout(timer);
  }, [form.schedule_cron, form.timezone]);

  const selectedServer = servers.find((server) => String(server.id) === form.server_id);

  const set = <K extends keyof JobFormState>(key: K, value: JobFormState[K]) =>
    setForm((current) => ({ ...current, [key]: value }));

  const submit = async () => {
    setBusy(true);
    setErrors({});
    try {
      if (row) {
        await updateJob(row.id, toJobInput(form, row));
      } else {
        await createJob(toJobInput(form, null));
      }
      onSaved();
      onClose();
    } catch (error) {
      setErrors(fieldErrorsOf(error));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form
      className="editor"
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
    >
      <div className="editor-head">
        <h3>{row ? `Edit ${row.name}` : "Create a job"}</h3>
        <button type="button" className="ghost" onClick={onClose}>
          Close
        </button>
      </div>
      {errors.form && <p className="error">{errors.form}</p>}
      <div className="grid">
        <Field label="Name" hint="For example nightly-pg-main." error={errors.name} wide>
          <input value={form.name} onChange={(event) => set("name", event.target.value)} />
        </Field>
        <Field label="Server" error={errors.server_id}>
          <select value={form.server_id} onChange={(event) => set("server_id", event.target.value)}>
            {servers.map((server) => (
              <option key={server.id} value={server.id}>
                {server.name}
              </option>
            ))}
          </select>
        </Field>
        <Field
          label="Run by"
          hint="The server scheduler, or one paired agent."
          error={errors.agent_id}
          wide
        >
          <select value={form.agent_id} onChange={(event) => set("agent_id", event.target.value)}>
            <option value="">DBMON server scheduler</option>
            {agents
              .filter((agent) => !agent.revoked)
              .map((agent) => (
                <option key={agent.id} value={agent.id}>
                  {agent.name}
                </option>
              ))}
          </select>
        </Field>
        <Field label="Database" hint="From the selected server." wide>
          <input
            className="mono"
            value={selectedServer?.database ?? ""}
            readOnly
            aria-readonly="true"
          />
        </Field>
        <Field label="Schedule" hint="Five cron fields, in the job timezone." error={errors.schedule_cron}>
          <input
            className="mono"
            value={form.schedule_cron}
            onChange={(event) => set("schedule_cron", event.target.value)}
          />
        </Field>
        <Field label="Timezone" hint="For example Asia/Tehran." error={errors.timezone}>
          <input value={form.timezone} onChange={(event) => set("timezone", event.target.value)} />
        </Field>
        <Field label="Next three runs" wide>
          {previewError ? (
            <span className="field-error">{previewError}</span>
          ) : preview.length === 0 ? (
            <span className="hint">No valid schedule yet.</span>
          ) : (
            <ul className="preview">
              {preview.map((moment) => (
                <li key={moment} className="mono">
                  {formatRun(moment, form.timezone)}
                </li>
              ))}
            </ul>
          )}
        </Field>
        <Field label="Retention days" error={errors.retention_days}>
          <input
            inputMode="numeric"
            value={form.retention_days}
            onChange={(event) => set("retention_days", event.target.value)}
          />
        </Field>
        <Field label="Retention copies" error={errors.retention_copies}>
          <input
            inputMode="numeric"
            value={form.retention_copies}
            onChange={(event) => set("retention_copies", event.target.value)}
          />
        </Field>
        <Field
          label="Destination"
          hint="Local directory on the DBMON host, for example /var/lib/dbmon/backups."
          error={errors.storage_target}
          wide
        >
          <input
            className="mono"
            value={form.storage_target}
            onChange={(event) => set("storage_target", event.target.value)}
          />
        </Field>
        <Field label="Second destination" error={errors.remote_destination_id} wide>
          <select
            value={form.remote_destination_id}
            onChange={(event) => set("remote_destination_id", event.target.value)}
          >
            <option value="">No remote copy</option>
            {destinations.map((destination) => (
              <option key={destination.id} value={destination.id}>
                {destination.name}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Enabled">
          <input
            type="checkbox"
            checked={form.enabled}
            onChange={(event) => set("enabled", event.target.checked)}
          />
        </Field>
      </div>
      <div className="editor-actions">
        <button type="submit" className="primary" disabled={busy}>
          {busy ? "Saving…" : row ? "Save changes" : "Create job"}
        </button>
      </div>
    </form>
  );
}

export function JobsTab() {
  const [jobs, setJobs] = useState<Job[]>([]);
  const [servers, setServers] = useState<Server[]>([]);
  const [destinations, setDestinations] = useState<Destination[]>([]);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [editor, setEditor] = useState<Editor<Job>>({ mode: "closed" });
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [runningId, setRunningId] = useState<number | null>(null);

  const load = () => {
    Promise.all([fetchJobs(), fetchServers(), fetchDestinations(), fetchAgents()])
      .then(([jobData, serverData, destinationData, agentData]) => {
        setJobs(jobData);
        setServers(serverData);
        setDestinations(destinationData);
        setAgents(agentData);
      })
      .catch((reason: unknown) => setError(messageOf(reason)));
  };

  useEffect(load, []);

  const remove = async (row: Job) => {
    if (!window.confirm(`Delete job ${row.name}?`)) {
      return;
    }
    setError(null);
    setNotice(null);
    try {
      await deleteJob(row.id);
      load();
      setNotice(`${row.name} deleted.`);
    } catch (failure) {
      const errors = fieldErrorsOf(failure);
      setError(errors.job ?? errors.form ?? "Delete failed.");
    }
  };

  const run = async (row: Job) => {
    setRunningId(row.id);
    setError(null);
    setNotice(null);
    try {
      const result = await runJobNow(row.id);
      setNotice(`Run ${result.id} of ${row.name} finished with status ${result.status}.`);
    } catch (failure) {
      const errors = fieldErrorsOf(failure);
      setError(errors.job ?? errors.form ?? "Run failed.");
    } finally {
      setRunningId(null);
    }
  };

  return (
    <div className={editor.mode === "closed" ? "layout single" : "layout"}>
      <section className="panel">
        <div className="panel-head">
          <h3>Backup jobs</h3>
          <button
            className="primary"
            onClick={() => setEditor({ mode: "new" })}
            disabled={servers.length === 0}
          >
            Create job
          </button>
        </div>
        <p className="panel-hint">
          The scheduler runs enabled jobs at their cron time. Use Run now to start one by hand.
        </p>
        {servers.length === 0 && (
          <p className="empty">Add a server on the Settings screen first.</p>
        )}
        {error && <p className="error">{error}</p>}
        {notice && <p className="notice">{notice}</p>}
        {jobs.length === 0 ? (
          <p className="empty">
            No jobs yet. Create the first job to schedule a backup.
          </p>
        ) : (
          <ul className="rows">
            {jobs.map((row) => (
              <li key={row.id} className="row">
                <div className="row-main">
                  <div className="row-title">
                    <strong>{row.name}</strong>
                    <span className={row.enabled ? "pill ok" : "pill warn"}>
                      {row.enabled ? "enabled" : "disabled"}
                    </span>
                  </div>
                  <p className="row-meta">
                    {row.server_name || `server ${row.server_id}`} · {row.server_database} ·{" "}
                    <span className="mono">{row.schedule_cron}</span> ({row.timezone}) ·{" "}
                    {row.agent_name ? `run by agent ${row.agent_name}` : "run by server"}
                  </p>
                  <p className="row-meta mono">{row.storage_target}</p>
                </div>
                <div className="row-actions">
                  <button
                    className="ghost"
                    onClick={() => void run(row)}
                    disabled={runningId === row.id || row.agent_id !== null}
                    title={row.agent_id ? "This job runs on its agent." : undefined}
                  >
                    {runningId === row.id ? "Running…" : "Run now"}
                  </button>
                  <button className="ghost" onClick={() => setEditor({ mode: "edit", row })}>
                    Edit
                  </button>
                  <button className="ghost danger" onClick={() => void remove(row)}>
                    Delete
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>
      {runningId !== null && (
        <div
          className="busy-overlay"
          role="alertdialog"
          aria-busy="true"
          aria-label="Starting a backup run"
        >
          <div className="busy-card">
            <span className="spinner" aria-hidden="true" />
            <p>Starting a backup run…</p>
            <p className="hint">Please wait. More clicks are blocked.</p>
          </div>
        </div>
      )}
      {editor.mode !== "closed" && (
        <JobEditor
          key={editor.mode === "edit" ? editor.row.id : "new"}
          editor={editor}
          servers={servers}
          destinations={destinations}
          agents={agents}
          onClose={() => setEditor({ mode: "closed" })}
          onSaved={load}
        />
      )}
    </div>
  );
}
