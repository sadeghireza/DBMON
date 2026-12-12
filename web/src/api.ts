export interface Health {
  status: string;
  version: string;
  database: string;
}

export interface Server {
  id: number;
  name: string;
  engine: string;
  version: string;
  host: string;
  port: number;
  database: string;
  username: string;
  tool_path: string | null;
  sslmode: string | null;
  is_scratch: boolean;
  enabled: boolean;
  password_set: boolean;
  version_family: string;
  version_label: string;
  detected_version: string | null;
  write_support: boolean;
  unsupported: string[];
  min_privileges: string[];
  created_at: string;
}

export interface OracleCompatibilityRow {
  family: string;
  label: string;
  support: string;
  datapump_client: string;
  min_privileges: string[];
  not_supported: string[];
  dump_parameters: string[];
}

export interface SqlServerCompatibilityRow {
  family: string;
  label: string;
  support: string;
  sqlcmd_client: string;
  min_privileges: string[];
  not_supported: string[];
  backup_kinds: string[];
}

export interface MongoCompatibilityRow {
  family: string;
  label: string;
  support: string;
  tools: string;
  min_privileges: string[];
  not_supported: string[];
  backup_kinds: string[];
}

export interface MysqlCompatibilityRow {
  family: string;
  label: string;
  support: string;
  client: string;
  min_privileges: string[];
  not_supported: string[];
  backup_kinds: string[];
}

export type ServerInput = Omit<
  Server,
  | "id"
  | "password_set"
  | "created_at"
  | "tool_path"
  | "sslmode"
  | "version_family"
  | "version_label"
  | "detected_version"
  | "write_support"
  | "unsupported"
  | "min_privileges"
> & {
  tool_path: string;
  sslmode: string;
  password?: string;
};

export interface Destination {
  id: number;
  name: string;
  kind: "local" | "sftp" | "s3";
  path: string;
  host: string;
  port: number;
  username: string;
  key_file: string;
  host_key_fingerprint: string;
  bucket: string;
  endpoint_url: string;
  region: string;
  path_style: boolean;
  min_free_percent: number;
  enabled: boolean;
  secret_set: boolean;
  created_at: string;
}

export type DestinationInput = Omit<Destination, "id" | "secret_set" | "created_at"> & {
  secret?: string;
};

export interface Job {
  id: number;
  name: string;
  server_id: number;
  server_name: string;
  agent_id: number | null;
  agent_name: string;
  server_database: string;
  schedule_cron: string;
  timezone: string;
  storage_target: string;
  remote_destination_id: number | null;
  retention_days: number;
  retention_copies: number;
  keep_daily: number;
  keep_weekly: number;
  keep_monthly: number;
  keep_yearly: number;
  size_cap_gb: number;
  remote_retention_days: number;
  remote_retention_copies: number;
  remote_keep_daily: number;
  remote_keep_weekly: number;
  remote_keep_monthly: number;
  remote_keep_yearly: number;
  agent_delivery: string;
  retention_summary: string;
  backup_kind: string;
  kind_label: string;
  parent_job_id: number | null;
  parent_name: string;
  runnable: boolean;
  chain_reason: string;
  schema_only: boolean;
  dump_format: string;
  parallel_jobs: number;
  oracle_remap_schema: string | null;
  oracle_remap_tablespace: string | null;
  oracle_directory: string | null;
  oracle_file_prefix: string | null;
  enabled: boolean;
  created_at: string | null;
}

export type JobInput = Omit<
  Job,
  | "id"
  | "server_name"
  | "agent_name"
  | "server_database"
  | "kind_label"
  | "parent_name"
  | "runnable"
  | "chain_reason"
  | "retention_summary"
  | "created_at"
>;

export interface LocationCheckResult {
  ok: boolean;
  message: string;
  path: string;
  free_bytes: number | null;
}

export interface BackupKind {
  key: string;
  label: string;
  description: string;
  requires_full: boolean;
  implemented: boolean;
  refused_reason?: string;
}

export interface ValidationCheck {
  name: string;
  ok: boolean;
  detail: string;
}

export interface JobValidation {
  ok: boolean;
  errors: Record<string, string>;
  checks: ValidationCheck[];
}

export interface RetentionPlan {
  files_kept: number;
  files_to_delete: number;
  bytes_kept: number;
  bytes_to_delete: number;
  chain_rule: string;
}

export interface RetentionFile {
  run_id: number;
  finished_at: string | null;
  size_bytes: number | null;
  artifact_path: string;
  reason: string;
}

export interface RetentionPreview {
  dry_run: boolean;
  policy: string;
  files: RetentionFile[];
  kept: RetentionFile[];
  bytes_freed: number;
  bytes_kept: number;
  agent_pending: number[];
  skipped: string[];
}

export interface RetentionCleanup {
  id: number;
  occurred_at: string;
  actor: string;
  message: string;
  policy_before: Record<string, unknown>;
  policy_after: Record<string, unknown>;
  removed_run_ids: number[];
  bytes_freed: number;
  skipped: string[];
}

export interface RetentionCleanupResult {
  removed_run_ids: number[];
  bytes_freed: number;
  agent_pending: number[];
  skipped: string[];
}

export interface AuditRow {
  id: number;
  occurred_at: string;
  local_time: string;
  timezone: string;
  user_id: number | null;
  username: string;
  client_ip: string;
  action: string;
  entity_type: string;
  entity_id: number | null;
  entity_name: string;
  field_name: string;
  old_value: string | null;
  new_value: string | null;
}

export interface AuditPage {
  items: AuditRow[];
  total: number;
  page: number;
  page_size: number;
}

export interface AuditOptions {
  users: string[];
  actions: string[];
  entity_types: string[];
}

export interface AuditFilters {
  username?: string;
  entity_type?: string;
  action?: string;
  entity_id?: number;
  search?: string;
  date_from?: string;
  date_to?: string;
  page?: number;
  page_size?: number;
}

export interface Artifact {
  run_id: number;
  job_id: number;
  job_name: string;
  chain_job: string;
  backup_kind: string;
  created_at: string;
  size_bytes: number | null;
  sha256: string | null;
  state: string;
  held: boolean;
  held_by: string;
  held_at: string | null;
  artifact_path: string | null;
}

export interface Agent {
  id: number;
  name: string;
  revoked: boolean;
  paired: boolean;
  last_seen_at: string | null;
  version: string;
  host_name: string;
  tls_fingerprint: string;
  pin_sha256: string;
  certificate_ok: boolean | null;
  created_at: string;
  jobs: string[];
}

export interface AgentCreated extends Agent {
  token: string;
  pairing_expires_at: string | null;
}

export interface DashboardKpis {
  runs_today: number;
  success_rate_7d: number | null;
  total_size_bytes: number;
  archived_size_bytes: number;
  held_size_bytes: number;
  last_failure_at: string | null;
  last_failure_job: string;
}

export interface DashboardDayRuns {
  date: string;
  succeeded: number;
  failed: number;
}

export interface DashboardDaySize {
  date: string;
  size_bytes: number;
}

export interface DashboardJob {
  id: number;
  name: string;
  enabled: boolean;
  agent_name: string;
  schedule_cron: string;
  timezone: string;
  last_status: string;
  last_run_at: string | null;
  last_size_bytes: number | null;
  last_duration_seconds: number | null;
  next_run_at: string | null;
}

export interface DashboardServer {
  id: number;
  name: string;
  engine: string;
  version: string;
  host: string;
  port: number;
  database: string;
  enabled: boolean;
  jobs: DashboardJob[];
}

export interface DashboardRecentRun {
  id: number;
  job_name: string;
  status: string;
  started_at: string;
  size_bytes: number | null;
  duration_seconds: number | null;
}

export interface Dashboard {
  generated_at: string;
  kpis: DashboardKpis;
  runs_series: DashboardDayRuns[];
  size_series: DashboardDaySize[];
  servers: DashboardServer[];
  recent_runs: DashboardRecentRun[];
}

export interface SchedulePreview {
  next_runs: string[];
  timezone: string;
}

export interface Run {
  id: number;
  job_id: number;
  job_name: string;
  status: string;
  started_at: string;
  finished_at: string | null;
  size_bytes: number | null;
  sha256: string | null;
  artifact_path: string | null;
  remote_status: string;
  restore_test_status: string | null;
  restore_tested_at: string | null;
  log_path: string | null;
  error: string | null;
  held: boolean;
  held_by: string;
  held_at: string | null;
  agent_cleanup: string;
}

export interface RestoreTestResult {
  status: string;
  detail: string;
  tables_checked: number;
  problems: string[];
}

export interface TelegramStatus {
  configured: boolean;
  enabled: boolean;
}

export interface EmailStatus {
  configured: boolean;
  enabled: boolean;
  host: string;
  port: number;
  username: string;
  from_address: string;
  to_address: string;
  use_tls: boolean;
  password_set: boolean;
}

export interface EmailInput {
  host: string;
  port: number;
  username: string;
  password?: string;
  from_address: string;
  to_address: string;
  use_tls: boolean;
  enabled: boolean;
}

export interface WebhookStatus {
  configured: boolean;
  enabled: boolean;
  url: string;
  secret_set: boolean;
}

export interface WebhookInput {
  url: string;
  secret?: string;
  enabled: boolean;
}

export interface SmsStatus {
  configured: boolean;
  enabled: boolean;
  driver: string;
  provider: string;
  secret_set: boolean;
}

export interface SmsInput {
  driver: string;
  credentials?: string;
  enabled: boolean;
}

export interface RunHealth {
  run_id: number;
  local: string;
  remote: string;
  manifest: string;
  detail: string;
}

export interface ManifestSummary {
  artifact_name: string;
  engine: string;
  engine_version: string;
  tool_version: string;
  size_bytes: number;
  sha256: string;
  destination: string;
  started_at: string;
  finished_at: string;
  fingerprint_tables: number | null;
  restore_test_status: string | null;
}

export interface RunDetail extends Run {
  manifest: ManifestSummary | null;
  manifest_error: string | null;
}

export interface TestResult {
  ok: boolean;
  message: string;
}

export class ApiError extends Error {
  readonly fieldErrors: Record<string, string>;
  readonly status: number;

  constructor(message: string, fieldErrors: Record<string, string> = {}, status = 0) {
    super(message);
    this.name = "ApiError";
    this.fieldErrors = fieldErrors;
    this.status = status;
  }
}

export const UNAUTHORIZED_EVENT = "dbmon:unauthorized";

let csrfToken = "";

export function setCsrfToken(token: string | null): void {
  csrfToken = token ?? "";
}

export interface Session {
  username: string;
  csrf_token: string;
  totp_enabled: boolean;
  role: string;
}

export interface LoginResult {
  username?: string | null;
  csrf_token?: string | null;
  totp_enabled?: boolean;
  totp_required?: boolean;
  role?: string | null;
}

export interface UserAccount {
  id: number;
  username: string;
  role: string;
  active: boolean;
  totp_enabled: boolean;
  created_at: string;
  updated_at: string | null;
}

export interface UserCreateInput {
  username: string;
  password: string;
  role: string;
  active: boolean;
}

interface RequestOptions extends RequestInit {
  skipAuthRedirect?: boolean;
}

function fieldErrorsFrom(body: unknown): Record<string, string> {
  if (!body || typeof body !== "object") {
    return {};
  }
  const record = body as Record<string, unknown>;
  const errors = record.errors;
  if (errors && typeof errors === "object") {
    const mapped: Record<string, string> = {};
    for (const [key, value] of Object.entries(errors)) {
      mapped[key] = String(value);
    }
    return mapped;
  }
  const detail = record.detail;
  if (Array.isArray(detail)) {
    const mapped: Record<string, string> = {};
    for (const item of detail) {
      const entry = item as { loc?: unknown[]; msg?: string };
      const loc = entry.loc ?? [];
      const field = String(loc[loc.length - 1] ?? "form");
      mapped[field] = entry.msg ?? "Invalid value.";
    }
    return mapped;
  }
  if (typeof detail === "string") {
    return { form: detail };
  }
  return {};
}

async function request<T>(path: string, options?: RequestOptions): Promise<T> {
  const { skipAuthRedirect, ...init } = options ?? {};
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...((init.headers as Record<string, string> | undefined) ?? {}),
  };
  if (csrfToken && init.method && init.method !== "GET") {
    headers["X-CSRF-Token"] = csrfToken;
  }
  const response = await fetch(path, { ...init, headers });
  if (response.status === 401 && !skipAuthRedirect) {
    window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
  }
  if (response.status === 204) {
    return undefined as T;
  }
  const text = await response.text();
  const body: unknown = text ? JSON.parse(text) : null;
  if (!response.ok) {
    const detail =
      body && typeof body === "object" && typeof (body as Record<string, unknown>).detail === "string"
        ? String((body as Record<string, unknown>).detail)
        : `${path} returned ${response.status}`;
    throw new ApiError(detail, fieldErrorsFrom(body), response.status);
  }
  return body as T;
}

const body = (value: unknown) => JSON.stringify(value);

export const fetchHealth = () => request<Health>("/api/health");
export const fetchSession = () => request<Session>("/api/auth/session", { skipAuthRedirect: true });
export const login = (username: string, password: string, totpCode?: string) =>
  request<LoginResult>("/api/auth/login", {
    method: "POST",
    body: body({ username, password, ...(totpCode ? { totp_code: totpCode } : {}) }),
    skipAuthRedirect: true,
  });
export const logout = () => request<{ ok: boolean }>("/api/auth/logout", { method: "POST" });
export const fetchRuns = () => request<Run[]>("/api/runs?limit=25");
export const fetchServers = () => request<Server[]>("/api/servers");
export const fetchDestinations = () => request<Destination[]>("/api/destinations");
export const fetchJobs = () => request<Job[]>("/api/jobs");
export const fetchRunHealth = (id: number) => request<RunHealth>(`/api/runs/${id}/checks`);
export const fetchRun = (id: number) => request<RunDetail>(`/api/runs/${id}`);
export const fetchSchedulePreview = (cron: string, timezone: string) =>
  request<SchedulePreview>(
    `/api/jobs/preview?cron=${encodeURIComponent(cron)}&timezone=${encodeURIComponent(
      timezone,
    )}&count=5`,
  );
export const fetchBackupKinds = (engine: string) =>
  request<BackupKind[]>(`/api/jobs/kinds?engine=${encodeURIComponent(engine)}`);
export const validateJob = (input: JobInput) =>
  request<JobValidation>("/api/jobs/validate", { method: "POST", body: body(input) });
export const checkJobLocation = (input: {
  server_id: number;
  directory: string;
  prefix: string;
}) =>
  request<LocationCheckResult>("/api/jobs/location/check", {
    method: "POST",
    body: body(input),
  });
export const duplicateJob = (id: number) =>
  request<Job>("/api/jobs/${id}/duplicate", { method: "POST" });
export const fetchRetentionPlan = (id: number) =>
  request<RetentionPlan>(`/api/jobs/${id}/retention-plan`);
export const fetchRetentionPreview = (id: number) =>
  request<RetentionPreview>(`/api/jobs/${id}/retention-preview`, { method: "POST" });
export const applyCleanup = (id: number) =>
  request<RetentionCleanupResult>(`/api/jobs/${id}/cleanup`, { method: "POST" });
export const fetchCleanups = (id: number) =>
  request<RetentionCleanup[]>(`/api/jobs/${id}/cleanups`);

export const fetchArtifacts = () => request<Artifact[]>("/api/artifacts");
export const fetchAudit = (filters: AuditFilters = {}) =>
  request<AuditPage>(`/api/audit?${auditQuery(filters)}`);
export const fetchAuditOptions = () => request<AuditOptions>("/api/audit/options");
export const auditCsvUrl = (filters: AuditFilters = {}) =>
  `/api/audit/export.csv?${auditQuery(filters)}`;

function auditQuery(filters: AuditFilters): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value !== undefined && value !== "" && value !== null) {
      params.set(key, String(value));
    }
  }
  return params.toString();
}
export const setArtifactHold = (runId: number, held: boolean) =>
  request<Artifact>(`/api/artifacts/${runId}/hold`, {
    method: "POST",
    body: body({ held }),
  });
export const createJob = (input: JobInput) =>
  request<Job>("/api/jobs", { method: "POST", body: body(input) });
export const updateJob = (id: number, input: JobInput) =>
  request<Job>(`/api/jobs/${id}`, { method: "PUT", body: body(input) });
export const deleteJob = (id: number) =>
  request<void>(`/api/jobs/${id}`, { method: "DELETE" });
export const runJobNow = (id: number) =>
  request<Run>(`/api/jobs/${id}/run`, { method: "POST" });
export const restoreTestRun = (id: number) =>
  request<RestoreTestResult>(`/api/runs/${id}/restore-test`, { method: "POST" });
export const fetchTelegram = () => request<TelegramStatus>("/api/settings/telegram");
export const saveTelegram = (input: {
  bot_token?: string;
  chat_id?: string;
  enabled: boolean;
}) =>
  request<TelegramStatus>("/api/settings/telegram", { method: "PUT", body: body(input) });
export const testTelegram = () =>
  request<TestResult>("/api/settings/telegram/test", { method: "POST" });
export const fetchEmail = () => request<EmailStatus>("/api/settings/email");
export const saveEmail = (input: EmailInput) =>
  request<EmailStatus>("/api/settings/email", { method: "PUT", body: body(input) });
export const testEmail = () =>
  request<TestResult>("/api/settings/email/test", { method: "POST" });
export const fetchWebhook = () => request<WebhookStatus>("/api/settings/webhook");
export const saveWebhook = (input: WebhookInput) =>
  request<WebhookStatus>("/api/settings/webhook", { method: "PUT", body: body(input) });
export const testWebhook = () =>
  request<TestResult>("/api/settings/webhook/test", { method: "POST" });
export const fetchSms = () => request<SmsStatus>("/api/settings/sms");
export interface PushStatus {
  configured: boolean;
  subscriptions: number;
  public_key: string;
}
export const fetchPush = () => request<PushStatus>("/api/settings/push");
export const testPush = () =>
  request<TestResult>("/api/settings/push/test", { method: "POST" });
export const saveSms = (input: SmsInput) =>
  request<SmsStatus>("/api/settings/sms", { method: "PUT", body: body(input) });
export const testSms = () =>
  request<TestResult>("/api/settings/sms/test", { method: "POST" });

export const createServer = (input: ServerInput) =>
  request<Server>("/api/servers", { method: "POST", body: body(input) });

export const updateServer = (id: number, input: ServerInput) =>
  request<Server>(`/api/servers/${id}`, { method: "PUT", body: body(input) });

export const deleteServer = (id: number) =>
  request<void>(`/api/servers/${id}`, { method: "DELETE" });

export const testServer = (id: number) =>
  request<TestResult>(`/api/servers/${id}/test`, { method: "POST" });

export const fetchOracleCompatibility = () =>
  request<OracleCompatibilityRow[]>("/api/oracle/compatibility");

export const fetchSqlServerCompatibility = () =>
  request<SqlServerCompatibilityRow[]>("/api/sqlserver/compatibility");

export const fetchMysqlCompatibility = () =>
  request<MysqlCompatibilityRow[]>("/api/mysql/compatibility");

export const fetchMongoCompatibility = () =>
  request<MongoCompatibilityRow[]>("/api/mongodb/compatibility");

export const createDestination = (input: DestinationInput) =>
  request<Destination>("/api/destinations", { method: "POST", body: body(input) });

export const updateDestination = (id: number, input: DestinationInput) =>
  request<Destination>(`/api/destinations/${id}`, { method: "PUT", body: body(input) });

export const deleteDestination = (id: number) =>
  request<void>(`/api/destinations/${id}`, { method: "DELETE" });

export const testDestination = (id: number) =>
  request<TestResult>(`/api/destinations/${id}/test`, { method: "POST" });

export const fetchDashboard = () => request<Dashboard>("/api/stats/dashboard");
export const fetchAgents = () => request<Agent[]>("/api/agents");
export const createAgent = (name: string) =>
  request<AgentCreated>("/api/agents", { method: "POST", body: body({ name }) });
export const revokeAgent = (id: number) =>
  request<Agent>(`/api/agents/${id}/revoke`, { method: "POST" });
export const setAgentPin = (id: number, pinSha256: string) =>
  request<Agent>(`/api/agents/${id}/pin`, {
    method: "POST",
    body: body({ pin_sha256: pinSha256 }),
  });

export const setJobRemote = (id: number, remoteDestinationId: number | null) =>
  request<Job>(`/api/jobs/${id}/remote`, {
    method: "PUT",
    body: body({ remote_destination_id: remoteDestinationId }),
  });

export const fetchUsers = () => request<UserAccount[]>("/api/users");
export const createUser = (input: UserCreateInput) =>
  request<UserAccount>("/api/users", { method: "POST", body: body(input) });
export const updateUser = (
  id: number,
  input: { role?: string; active?: boolean },
) => request<UserAccount>(`/api/users/${id}`, { method: "PATCH", body: body(input) });
export const resetUserPassword = (id: number, password: string) =>
  request<UserAccount>(`/api/users/${id}/password`, {
    method: "POST",
    body: body({ password }),
  });
export const disableUserTotp = (id: number) =>
  request<UserAccount>(`/api/users/${id}/totp/disable`, { method: "POST" });
export const deleteUser = (id: number) =>
  request<void>(`/api/users/${id}`, { method: "DELETE" });
