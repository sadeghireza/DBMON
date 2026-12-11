import { useEffect, useState, type ReactNode } from "react";
import {
  ApiError,
  applyCleanup,
  checkJobLocation,
  fetchCleanups,
  createJob,
  deleteJob,
  duplicateJob,
  fetchAgents,
  fetchBackupKinds,
  fetchDestinations,
  fetchJobs,
  fetchRetentionPlan,
  fetchRetentionPreview,
  fetchSchedulePreview,
  fetchServers,
  runJobNow,
  updateJob,
  validateJob,
  type Agent,
  type BackupKind,
  type Destination,
  type Job,
  type JobInput,
  type JobValidation,
  type LocationCheckResult,
  type RetentionCleanup,
  type RetentionCleanupResult,
  type RetentionPlan,
  type RetentionPreview,
  type Server,
} from "./api";
import { AuditHistory } from "./audit";
import { formatBytes, formatTime } from "./format";
import { useRole } from "./roles";
import { StatusChip } from "./ui";

type Editor<T> = { mode: "closed" } | { mode: "new" } | { mode: "edit"; row: T };

const SQLSERVER_CHAIN_NOTES: Record<string, string> = {
  full: "Starts a new chain. A later differential or log backup can point at this full backup.",
  differential: "Needs a full backup on the same server. The chain closes at the next full backup.",
  transaction_log: "Needs a full backup and an unbroken log chain. Do not skip a log backup.",
};

const MYSQL_CHAIN_NOTES: Record<string, string> = {
  full: "Starts a new chain. A binary log run replays on top of this dump.",
  differential: "Not available: MySQL and MariaDB have no differential backup. Use the binary log kind.",
  transaction_log: "Needs a full dump as its parent and log_bin=ON on the server.",
};

const MONGODB_CHAIN_NOTES: Record<string, string> = {
  full: "Starts a new chain. On a replica set it also records the oplog position.",
  differential: "Not available: MongoDB has no differential backup. Use the oplog kind.",
  transaction_log: "Needs a full dump as its parent and a replica set with an oplog.",
};

const STEPS = [
  "Database target",
  "Backup kind",
  "Schedule",
  "Storage",
  "Retention",
  "Notifications",
  "Review",
];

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
  backup_kind: string;
  parent_job_id: string;
  schema_only: boolean;
  dump_format: string;
  parallel_jobs: string;
  oracle_remap_schema: string;
  oracle_remap_tablespace: string;
  oracle_directory: string;
  oracle_file_prefix: string;
  agent_delivery: string;
  schedule_cron: string;
  timezone: string;
  storage_target: string;
  remote_destination_id: string;
  retention_days: string;
  retention_copies: string;
  keep_daily: string;
  keep_weekly: string;
  keep_monthly: string;
  keep_yearly: string;
  size_cap_gb: string;
  remote_retention_days: string;
  remote_retention_copies: string;
  remote_keep_daily: string;
  remote_keep_weekly: string;
  remote_keep_monthly: string;
  remote_keep_yearly: string;
  enabled: boolean;
}

function emptyJob(servers: Server[], destinations: Destination[]): JobFormState {
  const pick = servers.find((server) => server.engine === "postgresql") ?? servers[0];
  return {
    name: "",
    server_id: pick ? String(pick.id) : "",
    agent_id: "",
    backup_kind: "full",
    parent_job_id: "",
    schema_only: false,
    dump_format: "custom",
    parallel_jobs: "1",
    oracle_remap_schema: "",
    oracle_remap_tablespace: "",
    oracle_directory: pick?.engine === "oracle" ? "DATA_PUMP_DIR" : "",
    oracle_file_prefix: "",
    agent_delivery: "local",
    schedule_cron: "0 2 * * *",
    timezone: "Asia/Tehran",
    storage_target: destinations.find((row) => row.kind === "local")?.path ?? "",
    remote_destination_id: "",
    retention_days: "30",
    retention_copies: "7",
    keep_daily: "7",
    keep_weekly: "4",
    keep_monthly: "12",
    keep_yearly: "4",
    size_cap_gb: "0",
    remote_retention_days: "30",
    remote_retention_copies: "7",
    remote_keep_daily: "7",
    remote_keep_weekly: "4",
    remote_keep_monthly: "12",
    remote_keep_yearly: "4",
    enabled: true,
  };
}

function jobFormState(row: Job): JobFormState {
  return {
    name: row.name,
    server_id: String(row.server_id),
    agent_id: row.agent_id ? String(row.agent_id) : "",
    backup_kind: row.backup_kind,
    parent_job_id: row.parent_job_id ? String(row.parent_job_id) : "",
    schema_only: row.schema_only,
    dump_format: row.dump_format,
    parallel_jobs: String(row.parallel_jobs),
    oracle_remap_schema: row.oracle_remap_schema ?? "",
    oracle_remap_tablespace: row.oracle_remap_tablespace ?? "",
    oracle_directory: row.oracle_directory ?? "",
    oracle_file_prefix: row.oracle_file_prefix ?? "",
    agent_delivery: row.agent_delivery || "local",
    schedule_cron: row.schedule_cron,
    timezone: row.timezone,
    storage_target: row.storage_target,
    remote_destination_id: row.remote_destination_id ? String(row.remote_destination_id) : "",
    retention_days: String(row.retention_days),
    retention_copies: String(row.retention_copies),
    keep_daily: String(row.keep_daily),
    keep_weekly: String(row.keep_weekly),
    keep_monthly: String(row.keep_monthly),
    keep_yearly: String(row.keep_yearly),
    size_cap_gb: String(row.size_cap_gb),
    remote_retention_days: String(row.remote_retention_days),
    remote_retention_copies: String(row.remote_retention_copies),
    remote_keep_daily: String(row.remote_keep_daily),
    remote_keep_weekly: String(row.remote_keep_weekly),
    remote_keep_monthly: String(row.remote_keep_monthly),
    remote_keep_yearly: String(row.remote_keep_yearly),
    enabled: row.enabled,
  };
}

function toJobInput(form: JobFormState): JobInput {
  const directory = form.backup_kind === "directory";
  return {
    name: form.name.trim(),
    server_id: Number(form.server_id),
    agent_id: form.agent_id ? Number(form.agent_id) : null,
    backup_kind: form.backup_kind,
    parent_job_id: form.parent_job_id ? Number(form.parent_job_id) : null,
    schema_only: form.schema_only,
    dump_format: directory ? "directory" : form.dump_format,
    parallel_jobs: Number(form.parallel_jobs) || 1,
    oracle_remap_schema: form.oracle_remap_schema.trim() || null,
    oracle_remap_tablespace: form.oracle_remap_tablespace.trim() || null,
    oracle_directory: form.oracle_directory.trim().toUpperCase() || null,
    oracle_file_prefix: form.oracle_file_prefix.trim() || null,
    agent_delivery: form.agent_delivery,
    schedule_cron: form.schedule_cron.trim(),
    timezone: form.timezone.trim(),
    storage_target: form.storage_target.trim(),
    remote_destination_id: form.remote_destination_id
      ? Number(form.remote_destination_id)
      : null,
    retention_days: Number(form.retention_days),
    retention_copies: Number(form.retention_copies),
    keep_daily: Number(form.keep_daily),
    keep_weekly: Number(form.keep_weekly),
    keep_monthly: Number(form.keep_monthly),
    keep_yearly: Number(form.keep_yearly),
    size_cap_gb: Number(form.size_cap_gb),
    remote_retention_days: Number(form.remote_retention_days),
    remote_retention_copies: Number(form.remote_retention_copies),
    remote_keep_daily: Number(form.remote_keep_daily),
    remote_keep_weekly: Number(form.remote_keep_weekly),
    remote_keep_monthly: Number(form.remote_keep_monthly),
    remote_keep_yearly: Number(form.remote_keep_yearly),
    enabled: form.enabled,
  };
}

function formatRun(moment: string, timezone: string): string {
  return new Date(moment).toLocaleString(undefined, {
    timeZone: timezone,
    weekday: "short",
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function ScheduleBuilder({
  cron,
  onCron,
}: {
  cron: string;
  onCron: (value: string) => void;
}) {
  const [mode, setMode] = useState("daily");
  const [hours, setHours] = useState("6");
  const [time, setTime] = useState("02:00");
  const [day, setDay] = useState("1");
  const [monthDay, setMonthDay] = useState("1");
  const apply = (nextMode = mode) => {
    const [hour, minute] = time.split(":").map(Number);
    if (nextMode === "hours") {
      onCron(`0 */${Math.max(1, Number(hours) || 1)} * * *`);
    } else if (nextMode === "weekly") {
      onCron(`${minute || 0} ${hour || 0} * * ${day}`);
    } else if (nextMode === "monthly") {
      onCron(`${minute || 0} ${hour || 0} ${monthDay} * *`);
    } else {
      onCron(`${minute || 0} ${hour || 0} * * *`);
    }
  };
  return (
    <div className="builder">
      <select
        value={mode}
        onChange={(event) => {
          setMode(event.target.value);
          apply(event.target.value);
        }}
      >
        <option value="hours">Every N hours</option>
        <option value="daily">Daily at HH:MM</option>
        <option value="weekly">Weekly on a day</option>
        <option value="monthly">Monthly on a day</option>
      </select>
      {mode === "hours" ? (
        <input
          inputMode="numeric"
          value={hours}
          onChange={(event) => setHours(event.target.value)}
          onBlur={() => apply()}
          aria-label="Hours"
        />
      ) : (
        <input
          type="time"
          value={time}
          onChange={(event) => {
            setTime(event.target.value);
            apply();
          }}
          aria-label="Time"
        />
      )}
      {mode === "weekly" && (
        <select value={day} onChange={(event) => setDay(event.target.value)}>
          {["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"].map(
            (label, index) => (
              <option key={label} value={index}>
                {label}
              </option>
            ),
          )}
        </select>
      )}
      {mode === "monthly" && (
        <input
          inputMode="numeric"
          value={monthDay}
          onChange={(event) => setMonthDay(event.target.value)}
          aria-label="Day of month"
        />
      )}
      <button type="button" className="ghost" onClick={() => apply()}>
        Write cron
      </button>
      <span className="mono hint">{cron}</span>
    </div>
  );
}

function Review({ form, kinds }: { form: JobFormState; kinds: BackupKind[] }) {
  const kind = kinds.find((item) => item.key === form.backup_kind);
  return (
    <div className="review">
      <div>
        <span className="kpi-label">Job</span>
        <strong>{form.name}</strong>
      </div>
      <div>
        <span className="kpi-label">Backup kind</span>
        <span>{kind?.label ?? form.backup_kind}</span>
      </div>
      <div>
        <span className="kpi-label">Schedule</span>
        <span className="mono">
          {form.schedule_cron} · {form.timezone}
        </span>
      </div>
      <div>
        <span className="kpi-label">Storage</span>
        <span className="mono">{form.storage_target}</span>
      </div>
      <div>
        <span className="kpi-label">Retention</span>
        <span>
          {form.retention_days} days · {form.retention_copies} copies · GFS {form.keep_daily}/
          {form.keep_weekly}/{form.keep_monthly}/{form.keep_yearly}
        </span>
      </div>
      <div>
        <span className="kpi-label">Size cap</span>
        <span>{Number(form.size_cap_gb) > 0 ? `${form.size_cap_gb} GB` : "none"}</span>
      </div>
    </div>
  );
}

function JobEditor({
  editor,
  jobs,
  servers,
  destinations,
  agents,
  onClose,
  onSaved,
}: {
  editor: Editor<Job>;
  jobs: Job[];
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
  const [step, setStep] = useState(0);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [preview, setPreview] = useState<string[]>([]);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [kinds, setKinds] = useState<BackupKind[]>([]);
  const [validation, setValidation] = useState<JobValidation | null>(null);
  const [plan, setPlan] = useState<RetentionPlan | null>(null);
  const [location, setLocation] = useState<LocationCheckResult | null>(null);
  const [checking, setChecking] = useState(false);

  useEffect(() => {
    setForm(row ? jobFormState(row) : emptyJob(servers, destinations));
    setErrors({});
  }, [row, servers, destinations]);

  const selectedServer = servers.find((server) => String(server.id) === form.server_id);
  const engine = selectedServer?.engine ?? "postgresql";

  useEffect(() => {
    fetchBackupKinds(engine)
      .then((rows) => {
        setKinds(rows);
        if (rows.length && !rows.some((item) => item.key === form.backup_kind)) {
          set("backup_kind", rows[0].key);
        }
      })
      .catch((reason: unknown) => setPreviewError(messageOf(reason)));
  }, [engine]);

  useEffect(() => {
    const cron = form.schedule_cron.trim();
    if (!cron || !form.timezone) {
      setPreview([]);
      return;
    }
    const timer = window.setTimeout(() => {
      fetchSchedulePreview(cron, form.timezone)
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

  useEffect(() => {
    if (!row) {
      setPlan(null);
      return;
    }
    fetchRetentionPlan(row.id).then(setPlan).catch(() => setPlan(null));
  }, [row]);

  const set = <K extends keyof JobFormState>(key: K, value: JobFormState[K]) =>
    setForm((current) => ({ ...current, [key]: value }));

  const runLocationCheck = async () => {
    setChecking(true);
    setLocation(null);
    try {
      const result = await checkJobLocation({
        server_id: Number(form.server_id),
        directory: form.oracle_directory.trim(),
        prefix: form.oracle_file_prefix.trim(),
      });
      setLocation(result);
    } catch (failure) {
      setLocation({ ok: false, message: messageOf(failure), path: "", free_bytes: null });
    } finally {
      setChecking(false);
    }
  };

  const kind = kinds.find((item) => item.key === form.backup_kind);
  const reviewed = editor.mode === "new" && step === STEPS.length - 1;

  const submit = async () => {
    setBusy(true);
    setErrors({});
    try {
      const input = toJobInput(form);
      const result = await validateJob(input);
      setValidation(result);
      if (!result.ok) {
        setErrors(result.errors);
        return;
      }
      if (row) {
        await updateJob(row.id, input);
      } else {
        await createJob(input);
      }
      onSaved();
      onClose();
    } catch (error) {
      setErrors(fieldErrorsOf(error));
    } finally {
      setBusy(false);
    }
  };

  const field = (key: keyof JobFormState, errorKey = key) => errors[errorKey as string];

  const stepContent = (index: number) => {
    if (index === 0) {
      return (
        <div className="grid">
          <Field label="Name" hint="For example nightly-pg-main." error={field("name")} wide>
            <input value={form.name} onChange={(event) => set("name", event.target.value)} />
          </Field>
          <Field label="Server" error={field("server_id")}>
            <select
              value={form.server_id}
              onChange={(event) => {
                set("server_id", event.target.value);
                setLocation(null);
              }}
            >
              {servers.map((server) => (
                <option key={server.id} value={server.id}>
                  {server.name} · {server.engine} {server.version}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Run by" hint="Server scheduler, or one paired agent." error={field("agent_id")}>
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
          {form.agent_id && (
            <Field
              label="Artifact delivery"
              hint="Upload copies the file to DBMON storage. Local keeps it on the agent host."
              wide
            >
              <select
                value={form.agent_delivery}
                onChange={(event) => set("agent_delivery", event.target.value)}
              >
                <option value="local">Leave it on the agent host</option>
                <option value="upload">Upload it to DBMON storage</option>
              </select>
            </Field>
          )}
          <Field label="Database" hint="From the selected server." wide>
            <input className="mono" value={selectedServer?.database ?? ""} readOnly />
          </Field>
          {(engine === "oracle" ||
            engine === "postgresql" ||
            engine === "sqlserver" ||
            engine === "mysql" ||
            engine === "mariadb" ||
            engine === "mongodb") && (
            <div className="field wide">
              <p className="row-meta">
                <strong>Backup location on the target server</strong>
              </p>
            </div>
          )}
          {engine === "oracle" && (
            <>
              <Field
                label="Oracle DIRECTORY object"
                hint="Required. The Oracle DIRECTORY that holds the dump files for this job."
                error={field("oracle_directory")}
              >
                <input
                  className="mono"
                  value={form.oracle_directory}
                  onChange={(event) => set("oracle_directory", event.target.value)}
                />
              </Field>
              <Field
                label="File-name prefix"
                hint="Optional. A short prefix before the timestamp, for example nightly."
                error={field("oracle_file_prefix")}
              >
                <input
                  className="mono"
                  value={form.oracle_file_prefix}
                  onChange={(event) => set("oracle_file_prefix", event.target.value)}
                />
              </Field>
              <div className="field wide">
                <button
                  type="button"
                  className="ghost"
                  disabled={checking || !form.server_id}
                  onClick={() => void runLocationCheck()}
                >
                  {checking ? "Checking…" : "Check location"}
                </button>
                {location && (
                  <p className={location.ok ? "probe ok" : "probe bad"}>
                    <span className="dot" />
                    <span>{location.message}</span>
                  </p>
                )}
              </div>
            </>
          )}
          {engine === "sqlserver" && (
            <>
              <Field
                label="Backup folder on the server"
                hint="Required. For example D:\\Backups\\DBMON on the SQL Server."
                error={field("oracle_directory")}
              >
                <input
                  className="mono"
                  value={form.oracle_directory}
                  onChange={(event) => set("oracle_directory", event.target.value)}
                />
              </Field>
              <Field
                label="File-name prefix"
                hint="Optional. A short prefix before the timestamp, for example nightly."
                error={field("oracle_file_prefix")}
              >
                <input
                  className="mono"
                  value={form.oracle_file_prefix}
                  onChange={(event) => set("oracle_file_prefix", event.target.value)}
                />
              </Field>
              <div className="field wide">
                <button
                  type="button"
                  className="ghost"
                  disabled={checking || !form.server_id}
                  onClick={() => void runLocationCheck()}
                >
                  {checking ? "Checking…" : "Check location"}
                </button>
                {location && (
                  <p className={location.ok ? "probe ok" : "probe bad"}>
                    <span className="dot" />
                    <span>{location.message}</span>
                  </p>
                )}
              </div>
            </>
          )}
          {(engine === "mysql" || engine === "mariadb") && (
            <>
              <Field
                label="Dump folder on the DBMON host"
                hint="Required. mysqldump writes here, for example /var/backups/dbmon."
                error={field("oracle_directory")}
              >
                <input
                  className="mono"
                  value={form.oracle_directory}
                  onChange={(event) => set("oracle_directory", event.target.value)}
                />
              </Field>
              <Field
                label="File-name prefix"
                hint="Optional. A short prefix before the timestamp, for example nightly."
                error={field("oracle_file_prefix")}
              >
                <input
                  className="mono"
                  value={form.oracle_file_prefix}
                  onChange={(event) => set("oracle_file_prefix", event.target.value)}
                />
              </Field>
              <div className="field wide">
                <button
                  type="button"
                  className="ghost"
                  disabled={checking || !form.server_id}
                  onClick={() => void runLocationCheck()}
                >
                  {checking ? "Checking…" : "Check location"}
                </button>
                {location && (
                  <p className={location.ok ? "probe ok" : "probe bad"}>
                    <span className="dot" />
                    <span>{location.message}</span>
                  </p>
                )}
              </div>
            </>
          )}
          {engine === "mongodb" && (
            <>
              <Field
                label="Dump folder on the DBMON host"
                hint="Required. mongodump writes here, for example /var/backups/dbmon."
                error={field("oracle_directory")}
              >
                <input
                  className="mono"
                  value={form.oracle_directory}
                  onChange={(event) => set("oracle_directory", event.target.value)}
                />
              </Field>
              <Field
                label="File-name prefix"
                hint="Optional. A short prefix before the timestamp, for example nightly."
                error={field("oracle_file_prefix")}
              >
                <input
                  className="mono"
                  value={form.oracle_file_prefix}
                  onChange={(event) => set("oracle_file_prefix", event.target.value)}
                />
              </Field>
              <div className="field wide">
                <button
                  type="button"
                  className="ghost"
                  disabled={checking || !form.server_id}
                  onClick={() => void runLocationCheck()}
                >
                  {checking ? "Checking…" : "Check location"}
                </button>
                {location && (
                  <p className={location.ok ? "probe ok" : "probe bad"}>
                    <span className="dot" />
                    <span>{location.message}</span>
                  </p>
                )}
              </div>
            </>
          )}
          {engine === "postgresql" && (
            <div className="field wide">
              <p className="panel-hint">
                PostgreSQL streams the dump to DBMON storage. No path is needed on the
                database server.
              </p>
            </div>
          )}
        </div>
      );
    }
    if (index === 1) {
      return (
        <div className="grid">
          <div className="kind-grid wide">
            {kinds.map((item) => (
              <button
                type="button"
                key={item.key}
                className={form.backup_kind === item.key ? "kind-card active" : "kind-card"}
                disabled={!item.implemented}
                onClick={() => {
                  set("backup_kind", item.key);
                  if (item.key === "directory") {
                    set("dump_format", "directory");
                  }
                  if (item.requires_full && !form.parent_job_id) {
                    const parent = jobs.find(
                      (job) => job.server_id === Number(form.server_id) && job.backup_kind === "full",
                    );
                    if (parent) {
                      set("parent_job_id", String(parent.id));
                    }
                  }
                }}
              >
                <span className="row-title">
                  <strong>{item.label}</strong>
                  {!item.implemented && (
                    <span className="tag">{item.refused_reason ? "not available" : "next piece"}</span>
                  )}
                </span>
                <span className="row-sub">{item.description}</span>
                <span className="row-sub">
                  {(engine === "sqlserver" && SQLSERVER_CHAIN_NOTES[item.key]) ||
                    ((engine === "mysql" || engine === "mariadb") &&
                      MYSQL_CHAIN_NOTES[item.key]) ||
                    (engine === "mongodb" && MONGODB_CHAIN_NOTES[item.key]) ||
                    (item.requires_full
                      ? "Needs a successful full backup."
                      : "Starts a new chain.")}
                </span>
              </button>
            ))}
          </div>
          {kind?.requires_full && (
            <Field
              label="Parent full job"
              hint="The full backup this chain piece depends on."
              error={field("parent_job_id")}
              wide
            >
              <select
                value={form.parent_job_id}
                onChange={(event) => set("parent_job_id", event.target.value)}
              >
                <option value="">Choose a full job</option>
                {jobs
                  .filter(
                    (job) =>
                      job.server_id === Number(form.server_id) &&
                      (job.backup_kind === "full" || job.backup_kind === "level0"),
                  )
                  .map((job) => (
                    <option key={job.id} value={job.id}>
                      {job.name} · {job.kind_label}
                    </option>
                  ))}
              </select>
            </Field>
          )}
          {engine === "oracle" && (
            <>
              <Field
                label="Parallel workers"
                hint="Data Pump PARALLEL value, 1 to 16."
                error={field("parallel_jobs")}
              >
                <input
                  inputMode="numeric"
                  value={form.parallel_jobs}
                  onChange={(event) => set("parallel_jobs", event.target.value)}
                />
              </Field>
              <Field
                label="Restore test schema"
                hint="The scratch schema name on the Oracle test server. Empty keeps the source owner."
                error={field("oracle_remap_schema")}
              >
                <input
                  className="mono"
                  value={form.oracle_remap_schema}
                  onChange={(event) => set("oracle_remap_schema", event.target.value)}
                />
              </Field>
              <Field
                label="Restore test tablespace remap"
                hint="SOURCE:TARGET. Empty keeps the source tablespaces."
                error={field("oracle_remap_tablespace")}
              >
                <input
                  className="mono"
                  value={form.oracle_remap_tablespace}
                  onChange={(event) => set("oracle_remap_tablespace", event.target.value)}
                />
              </Field>
            </>
          )}
          {engine === "postgresql" && (form.backup_kind === "full" || form.backup_kind === "directory") && (
            <>
              {form.backup_kind === "full" && (
                <Field label="Format" hint="Directory format uses parallel workers.">
                  <select
                    value={form.dump_format}
                    onChange={(event) => set("dump_format", event.target.value)}
                  >
                    <option value="custom">Custom · one file</option>
                    <option value="directory">Directory · parallel</option>
                  </select>
                </Field>
              )}
              {(form.backup_kind === "directory" || form.dump_format === "directory") && (
                <Field label="Parallel jobs" hint="1 to 16 pg_dump workers." error={field("parallel_jobs")}>
                  <input
                    inputMode="numeric"
                    value={form.parallel_jobs}
                    onChange={(event) => set("parallel_jobs", event.target.value)}
                  />
                </Field>
              )}
              <Field label="Schema only" hint="No row data. Small and fast.">
                <input
                  type="checkbox"
                  checked={form.schema_only}
                  onChange={(event) => set("schema_only", event.target.checked)}
                />
              </Field>
            </>
          )}
          {engine === "postgresql" && form.backup_kind === "schema" && (
            <Field label="Schema only" wide>
              <input type="checkbox" checked readOnly />
            </Field>
          )}
        </div>
      );
    }
    if (index === 2) {
      return (
        <div className="grid">
          <Field label="Plain-language builder" wide>
            <ScheduleBuilder cron={form.schedule_cron} onCron={(value) => set("schedule_cron", value)} />
          </Field>
          <Field label="Cron" hint="Five fields, in the job timezone." error={field("schedule_cron")}>
            <input
              className="mono"
              value={form.schedule_cron}
              onChange={(event) => set("schedule_cron", event.target.value)}
            />
          </Field>
          <Field label="Timezone" hint="For example Asia/Tehran." error={field("timezone")}>
            <input value={form.timezone} onChange={(event) => set("timezone", event.target.value)} />
          </Field>
          <Field label="Next five runs" wide>
            {previewError ? (
              <span className="field-error">{previewError}</span>
            ) : preview.length === 0 ? (
              <span className="hint">No valid schedule yet.</span>
            ) : (
              <ul className="preview">
                {preview.slice(0, 5).map((moment) => (
                  <li key={moment} className="mono">
                    {formatRun(moment, form.timezone)}
                  </li>
                ))}
              </ul>
            )}
          </Field>
        </div>
      );
    }
    if (index === 3) {
      return (
        <div className="grid">
          <Field
            label="Destination"
            hint="Local directory on the DBMON host, or on the agent host."
            error={field("storage_target")}
            wide
          >
            <input
              className="mono"
              value={form.storage_target}
              onChange={(event) => set("storage_target", event.target.value)}
            />
          </Field>
          <Field label="Second destination" hint="It keeps its own retention." error={field("remote_destination_id")} wide>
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
        </div>
      );
    }
    if (index === 4) {
      return (
        <div className="stack">
          <div className="grid">
            <Field label="Keep days" error={field("retention_days")}>
              <input
                inputMode="numeric"
                value={form.retention_days}
                onChange={(event) => set("retention_days", event.target.value)}
              />
            </Field>
            <Field label="Keep at least copies" error={field("retention_copies")}>
              <input
                inputMode="numeric"
                value={form.retention_copies}
                onChange={(event) => set("retention_copies", event.target.value)}
              />
            </Field>
            <Field label="Daily" error={field("keep_daily")}>
              <input
                inputMode="numeric"
                value={form.keep_daily}
                onChange={(event) => set("keep_daily", event.target.value)}
              />
            </Field>
            <Field label="Weekly">
              <input
                inputMode="numeric"
                value={form.keep_weekly}
                onChange={(event) => set("keep_weekly", event.target.value)}
              />
            </Field>
            <Field label="Monthly">
              <input
                inputMode="numeric"
                value={form.keep_monthly}
                onChange={(event) => set("keep_monthly", event.target.value)}
              />
            </Field>
            <Field label="Yearly">
              <input
                inputMode="numeric"
                value={form.keep_yearly}
                onChange={(event) => set("keep_yearly", event.target.value)}
              />
            </Field>
            <Field label="Total size cap (GB)" hint="0 means no cap." wide>
              <input
                inputMode="decimal"
                value={form.size_cap_gb}
                onChange={(event) => set("size_cap_gb", event.target.value)}
              />
            </Field>
          </div>
          <div className="rule-box">
            <strong>Chain rule</strong>
            <p>
              A full backup is never deleted while a retained differential or log piece needs it.
              The policy keeps at most {form.keep_daily} daily, {form.keep_weekly} weekly,{" "}
              {form.keep_monthly} monthly and {form.keep_yearly} yearly files, plus{" "}
              {form.retention_copies} copies and {form.retention_days} days.
            </p>
            {plan && (
              <p className="mono">
                Now: {plan.files_kept} files kept · {plan.files_to_delete} to delete ·{" "}
                {formatBytes(plan.bytes_to_delete)} free
              </p>
            )}
          </div>
          {form.remote_destination_id && (
            <div className="grid">
              <Field label="Second destination days">
                <input
                  inputMode="numeric"
                  value={form.remote_retention_days}
                  onChange={(event) => set("remote_retention_days", event.target.value)}
                />
              </Field>
              <Field label="Second destination copies">
                <input
                  inputMode="numeric"
                  value={form.remote_retention_copies}
                  onChange={(event) => set("remote_retention_copies", event.target.value)}
                />
              </Field>
              <Field label="Remote daily">
                <input
                  inputMode="numeric"
                  value={form.remote_keep_daily}
                  onChange={(event) => set("remote_keep_daily", event.target.value)}
                />
              </Field>
              <Field label="Remote weekly">
                <input
                  inputMode="numeric"
                  value={form.remote_keep_weekly}
                  onChange={(event) => set("remote_keep_weekly", event.target.value)}
                />
              </Field>
              <Field label="Remote monthly">
                <input
                  inputMode="numeric"
                  value={form.remote_keep_monthly}
                  onChange={(event) => set("remote_keep_monthly", event.target.value)}
                />
              </Field>
              <Field label="Remote yearly">
                <input
                  inputMode="numeric"
                  value={form.remote_keep_yearly}
                  onChange={(event) => set("remote_keep_yearly", event.target.value)}
                />
              </Field>
            </div>
          )}
        </div>
      );
    }
    if (index === 5) {
      return (
        <div className="grid">
          <Field label="Enabled" hint="The scheduler runs this job at its cron time." wide>
            <input
              type="checkbox"
              checked={form.enabled}
              onChange={(event) => set("enabled", event.target.checked)}
            />
          </Field>
          <div className="rule-box wide">
            <strong>Notifications</strong>
            <p>
              Failures go to every channel enabled in Settings → Alerts: Telegram, email,
              webhook and SMS. A missed run and a low storage destination use the same path.
            </p>
          </div>
        </div>
      );
    }
    return (
      <div className="stack">
        <Review form={form} kinds={kinds} />
        {validation && (
          <div className="checks">
            {validation.checks.map((check) => (
              <div key={check.name} className="check">
                <span className={`dot ${check.ok ? "ok" : "down"}`} />
                <strong>{check.name}</strong>
                <span className="row-sub">{check.detail}</span>
              </div>
            ))}
          </div>
        )}
        {Object.keys(errors).length > 0 && (
          <p className="error">Fix the marked fields before you save.</p>
        )}
      </div>
    );
  };

  const allSteps = editor.mode === "edit";
  return (
    <form
      className="editor wizard"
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
      {allSteps ? (
        <div className="stack">
          {STEPS.map((label, index) => (
            <section key={label} className="wizard-section">
              <h3>
                {index + 1}. {label}
              </h3>
              {stepContent(index)}
            </section>
          ))}
        </div>
      ) : (
        <>
          <ol className="stepper">
            {STEPS.map((label, index) => (
              <li
                key={label}
                className={index === step ? "active" : index < step ? "done" : ""}
                onClick={() => setStep(index)}
              >
                <span className="mono">{index + 1}</span>
                {label}
              </li>
            ))}
          </ol>
          <section className="wizard-section">{stepContent(step)}</section>
        </>
      )}
      <div className="editor-actions">
        {!allSteps && step > 0 && (
          <button type="button" className="ghost" onClick={() => setStep(step - 1)}>
            Back
          </button>
        )}
        {!allSteps && step < STEPS.length - 1 && (
          <button type="button" className="primary" onClick={() => setStep(step + 1)}>
            Next
          </button>
        )}
        {(allSteps || reviewed) && (
          <button type="submit" className="primary" disabled={busy}>
            {busy ? "Saving…" : row ? "Save changes" : "Validate and save"}
          </button>
        )}
      </div>
    </form>
  );
}

function CleanupPreview({
  row,
  onClose,
}: {
  row: Job;
  onClose: () => void;
}) {
  const { can } = useRole();
  const [data, setData] = useState<RetentionPreview | null>(null);
  const [cleanups, setCleanups] = useState<RetentionCleanup[]>([]);
  const [result, setResult] = useState<RetentionCleanupResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = () => {
    fetchRetentionPreview(row.id)
      .then(setData)
      .catch((reason: unknown) => setError(messageOf(reason)));
    fetchCleanups(row.id)
      .then(setCleanups)
      .catch(() => setCleanups([]));
  };

  useEffect(load, [row.id]);

  const apply = async () => {
    const files = data?.files.length ?? 0;
    const pending = data?.agent_pending.length ?? 0;
    const ok = window.confirm(
      `Delete ${files} file(s) for ${row.name} and free ${formatBytes(data?.bytes_freed ?? 0)}?` +
        (pending ? ` ${pending} run(s) will be marked agent-side pending and kept.` : ""),
    );
    if (!ok) {
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const applied = await applyCleanup(row.id);
      setResult(applied);
      load();
    } catch (failure) {
      setError(messageOf(failure));
    } finally {
      setBusy(false);
    }
  };

  const fileTable = (files: RetentionPreview["files"], empty: string) =>
    files.length === 0 ? (
      <p className="empty">{empty}</p>
    ) : (
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Date</th>
              <th>Run</th>
              <th>Size</th>
              <th>File</th>
              <th>Why</th>
            </tr>
          </thead>
          <tbody>
            {files.map((file) => (
              <tr key={file.run_id}>
                <td className="mono">{formatTime(file.finished_at)}</td>
                <td className="mono">{file.run_id}</td>
                <td className="mono">{formatBytes(file.size_bytes)}</td>
                <td className="mono">{file.artifact_path.split("/").pop()}</td>
                <td>{file.reason}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );

  return (
    <div className="busy-overlay" role="dialog" aria-label="Cleanup preview" onClick={onClose}>
      <div className="busy-card preview-card" onClick={(event) => event.stopPropagation()}>
        <h3>Cleanup · {row.name}</h3>
        {error && <p className="error">{error}</p>}
        {!data && !error && <p className="hint">Reading the policy…</p>}
        {data && (
          <>
            <p className="panel-hint">Policy: {data.policy}</p>
            <p className="row-meta">
              This preview changes nothing. A confirm frees {formatBytes(data.bytes_freed)} and
              keeps {formatBytes(data.bytes_kept)}.
            </p>
            <h4>Would be deleted</h4>
            {fileTable(data.files, "No file is out of policy now.")}
            <h4>Would stay</h4>
            {fileTable(data.kept, "No stored file.")}
            {data.agent_pending.length > 0 && (
              <p className="hint">
                Agent-side pending: run {data.agent_pending.join(", ")}. The file stays until the
                agent deletes its own copy.
              </p>
            )}
            {data.skipped.length > 0 && (
              <p className="hint">Kept: {data.skipped.join(" · ")}</p>
            )}
            {result && (
              <p className="notice">
                Removed {result.removed_run_ids.length} file(s), freed{" "}
                {formatBytes(result.bytes_freed)}.{result.agent_pending.length
                  ? ` ${result.agent_pending.length} run(s) marked agent-side pending.`
                  : ""}
              </p>
            )}
            <div className="row-actions">
              {can("manage") && (
                <button
                  type="button"
                  className="primary"
                  disabled={busy || (data.files.length === 0 && data.agent_pending.length === 0)}
                  onClick={() => void apply()}
                >
                  {busy ? "Applying…" : "Confirm cleanup"}
                </button>
              )}
              <button type="button" className="ghost" onClick={onClose}>
                Close
              </button>
            </div>
            <h4>Recorded cleanups</h4>
            {cleanups.length === 0 ? (
              <p className="empty">No cleanup has run for this job.</p>
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Date</th>
                      <th>Who</th>
                      <th>Runs removed</th>
                      <th>Freed</th>
                    </tr>
                  </thead>
                  <tbody>
                    {cleanups.map((item) => (
                      <tr key={item.id}>
                        <td className="mono">{formatTime(item.occurred_at)}</td>
                        <td>{item.actor}</td>
                        <td className="mono">
                          {item.removed_run_ids.length ? item.removed_run_ids.join(", ") : "none"}
                        </td>
                        <td className="mono">{formatBytes(item.bytes_freed)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
        {!data && (
          <button type="button" className="ghost" onClick={onClose}>
            Close
          </button>
        )}
      </div>
    </div>
  );
}

export function JobsTab() {
  const { can } = useRole();
  const [jobs, setJobs] = useState<Job[]>([]);
  const [servers, setServers] = useState<Server[]>([]);
  const [destinations, setDestinations] = useState<Destination[]>([]);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [editor, setEditor] = useState<Editor<Job>>({ mode: "closed" });
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [runningId, setRunningId] = useState<number | null>(null);
  const [previewFor, setPreviewFor] = useState<Job | null>(null);
  const [historyFor, setHistoryFor] = useState<Job | null>(null);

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
      load();
    } catch (failure) {
      const errors = fieldErrorsOf(failure);
      setError(errors.job ?? errors.form ?? "Run failed.");
    } finally {
      setRunningId(null);
    }
  };

  const duplicate = async (row: Job) => {
    try {
      await duplicateJob(row.id);
      setNotice(`${row.name} duplicated as a disabled draft.`);
      load();
    } catch (failure) {
      setError(messageOf(failure));
    }
  };

  return (
    <div className={editor.mode === "closed" ? "layout single" : "layout"}>
      <section className="panel">
        <div className="panel-head">
          <h3>Backup jobs</h3>
          {can("manage") && (
            <button
              className="primary"
              onClick={() => setEditor({ mode: "new" })}
              disabled={servers.length === 0}
            >
              Create job
            </button>
          )}
        </div>
        <p className="panel-hint">
          A job is one target, one backup kind and one retention policy. The chain rule keeps a
          parent full while a child still needs it.
        </p>
        {servers.length === 0 && (
          <p className="empty">Add a server on the Servers screen first.</p>
        )}
        {error && <p className="error">{error}</p>}
        {notice && <p className="notice">{notice}</p>}
        {jobs.length === 0 ? (
          <p className="empty">No jobs yet. Create the first job to schedule a backup.</p>
        ) : (
          <ul className="rows">
            {jobs.map((row) => (
              <li key={row.id} className="row">
                <div className="row-main">
                  <div className="row-title">
                    <strong>{row.name}</strong>
                    <StatusChip status={row.enabled ? "enabled" : "disabled"} />
                    <span className="tag">{row.kind_label || row.backup_kind}</span>
                    {!row.runnable && <span className="tag">chain waiting</span>}
                  </div>
                  <p className="row-meta">
                    {row.server_name || `server ${row.server_id}`} · {row.server_database} ·{" "}
                    <span className="mono">{row.schedule_cron}</span> ({row.timezone}) ·{" "}
                    {row.agent_name ? `agent ${row.agent_name}` : "direct"}
                  </p>
                  <p className="row-meta mono">{row.storage_target}</p>
                  <p className="row-meta">Retention: {row.retention_summary}</p>
                  {row.parent_name && (
                    <p className="row-meta">Chain: needs full {row.parent_name}</p>
                  )}
                  {!row.runnable && row.chain_reason && (
                    <p className="field-error">{row.chain_reason}</p>
                  )}
                </div>
                <div className="row-actions">
                  {can("run") && (
                    <button
                      className="ghost"
                      onClick={() => void run(row)}
                      disabled={runningId === row.id || row.agent_id !== null || !row.runnable}
                      title={row.chain_reason || (row.agent_id ? "This job runs on its agent." : "")}
                    >
                      {runningId === row.id ? "Running…" : "Run now"}
                    </button>
                  )}
                  <button className="ghost" onClick={() => setPreviewFor(row)}>
                    Cleanup preview
                  </button>
                  <button className="ghost" onClick={() => setHistoryFor(row)}>
                    History
                  </button>
                  {can("manage") && (
                    <>
                      <button className="ghost" onClick={() => void duplicate(row)}>
                        Duplicate
                      </button>
                      <button className="ghost" onClick={() => setEditor({ mode: "edit", row })}>
                        Edit
                      </button>
                      <button className="ghost danger" onClick={() => void remove(row)}>
                        Delete
                      </button>
                    </>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>
      {previewFor && <CleanupPreview row={previewFor} onClose={() => setPreviewFor(null)} />}
      {historyFor && (
        <div className="busy-overlay" role="dialog" aria-label="Job history" onClick={() => setHistoryFor(null)}>
          <div className="busy-card preview-card" onClick={(event) => event.stopPropagation()}>
            <h3>History · {historyFor.name}</h3>
            <AuditHistory entityType="job" entityId={historyFor.id} />
            <button className="ghost" onClick={() => setHistoryFor(null)}>
              Close
            </button>
          </div>
        </div>
      )}
      {runningId !== null && (
        <div className="busy-overlay" role="alertdialog" aria-busy="true" aria-label="Starting a backup run">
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
          jobs={jobs}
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
