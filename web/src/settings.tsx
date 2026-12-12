import { useEffect, useState, type ReactNode } from "react";
import {
  ApiError,
  createDestination,
  fetchEmail,
  fetchPush,
  fetchSms,
  fetchTelegram,
  fetchWebhook,
  saveEmail,
  saveSms,
  saveTelegram,
  saveWebhook,
  testEmail,
  testPush,
  testSms,
  testTelegram,
  testWebhook,
  createServer,
  deleteDestination,
  deleteServer,
  fetchDestinations,
  fetchJobs,
  fetchServers,
  setJobRemote,
  testDestination,
  testServer,
  updateDestination,
  updateServer,
  type Destination,
  type DestinationInput,
  type Job,
  type Server,
  type ServerInput,
  type EmailStatus,
  type PushStatus,
  type SmsStatus,
  type TelegramStatus,
  type TestResult,
  type WebhookStatus,
} from "./api";
import { useRole } from "./roles";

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

function StatePill({ ok, label }: { ok: boolean; label: string }) {
  return <span className={ok ? "pill ok" : "pill warn"}>{label}</span>;
}

/* ------------------------------------------------------------------ servers */

interface ServerFormState {
  name: string;
  engine: string;
  version: string;
  host: string;
  port: string;
  database: string;
  username: string;
  password: string;
  tool_path: string;
  sslmode: string;
  is_scratch: boolean;
  enabled: boolean;
}

function emptyServer(): ServerFormState {
  return {
    name: "",
    engine: "postgresql",
    version: "16",
    host: "",
    port: "5432",
    database: "",
    username: "",
    password: "",
    tool_path: "",
    sslmode: "",
    is_scratch: false,
    enabled: true,
  };
}

function serverFormState(row: Server): ServerFormState {
  return {
    name: row.name,
    engine: row.engine,
    version: row.version,
    host: row.host,
    port: String(row.port),
    database: row.database,
    username: row.username,
    password: "",
    tool_path: row.tool_path ?? "",
    sslmode: row.sslmode ?? "",
    is_scratch: row.is_scratch,
    enabled: row.enabled,
  };
}

function toServerInput(form: ServerFormState): ServerInput {
  return {
    name: form.name.trim(),
    engine: form.engine,
    version: form.version.trim(),
    host: form.host.trim(),
    port: Number(form.port),
    database: form.database.trim(),
    username: form.username.trim(),
    tool_path: form.tool_path.trim(),
    sslmode: form.sslmode.trim(),
    is_scratch: form.is_scratch,
    enabled: form.enabled,
    ...(form.password ? { password: form.password } : {}),
  };
}

function ServerEditor({
  editor,
  onClose,
  onSaved,
}: {
  editor: Editor<Server>;
  onClose: () => void;
  onSaved: () => void;
}) {
  const row = editor.mode === "edit" ? editor.row : null;
  const [form, setForm] = useState<ServerFormState>(row ? serverFormState(row) : emptyServer());
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setForm(row ? serverFormState(row) : emptyServer());
    setErrors({});
  }, [row]);

  const set = <K extends keyof ServerFormState>(key: K, value: ServerFormState[K]) =>
    setForm((current) => ({ ...current, [key]: value }));

  const submit = async () => {
    setBusy(true);
    setErrors({});
    try {
      if (row) {
        await updateServer(row.id, toServerInput(form));
      } else {
        await createServer(toServerInput(form) as ServerInput & { password: string });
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
        <h3>{row ? `Edit ${row.name}` : "Add a server"}</h3>
        <button type="button" className="ghost" onClick={onClose}>
          Close
        </button>
      </div>
      {errors.form && <p className="error">{errors.form}</p>}
      <div className="grid">
        <Field label="Name" hint="Short name, for example pg-main." error={errors.name}>
          <input value={form.name} onChange={(event) => set("name", event.target.value)} />
        </Field>
        <Field label="Engine" error={errors.engine}>
          <select
            value={form.engine}
            onChange={(event) => {
              const next = event.target.value;
              set("engine", next);
              if (next === "postgresql") {
                if (form.version === "19c" || form.version === "2022") set("version", "16");
                if (form.port === "1521" || form.port === "1433") set("port", "5432");
              }
              if (next === "oracle") {
                if (form.version === "16" || form.version === "2022") set("version", "19c");
                if (form.port === "5432" || form.port === "1433") set("port", "1521");
              }
              if (next === "sqlserver") {
                if (form.version === "16" || form.version === "19c") set("version", "2022");
                if (form.port === "5432" || form.port === "1521") set("port", "1433");
              }
              if (next === "mysql") {
                if (form.version === "16" || form.version === "2022" || form.version === "19c") {
                  set("version", "8.0");
                }
                if (form.port !== "3306") set("port", "3306");
              }
              if (next === "mariadb") {
                if (form.version === "16" || form.version === "2022" || form.version === "19c") {
                  set("version", "10.11");
                }
                if (form.port !== "3306") set("port", "3306");
              }
              if (next === "mongodb") {
                if (form.version === "16" || form.version === "2022" || form.version === "19c") {
                  set("version", "7.0");
                }
                if (form.port !== "27017") set("port", "27017");
              }
            }}
          >
            <option value="postgresql">PostgreSQL</option>
            <option value="oracle">Oracle</option>
            <option value="sqlserver">SQL Server</option>
            <option value="mysql">MySQL</option>
            <option value="mariadb">MariaDB</option>
            <option value="mongodb">MongoDB</option>
          </select>
        </Field>
        <Field
          label="Engine version"
          hint={
            form.engine === "oracle"
              ? "Family or release, for example 19c, 21c, 23ai or 19.3.0."
              : form.engine === "sqlserver"
                ? "Family, for example 2016, 2019 or 2022."
                : form.engine === "mysql"
                  ? "Family, for example 5.7, 8.0 or 8.4."
                  : form.engine === "mariadb"
                    ? "Family, for example 10.11 or 10.x."
                    : form.engine === "mongodb"
                      ? "Family, for example 4.4, 5.0, 6.0, 7.0 or 8.0."
                      : "Major version, for example 16."
          }
          error={errors.version}
        >
          <input value={form.version} onChange={(event) => set("version", event.target.value)} />
        </Field>
        <Field label="Port" error={errors.port}>
          <input
            inputMode="numeric"
            value={form.port}
            onChange={(event) => set("port", event.target.value)}
          />
        </Field>
        <Field label="Host" wide error={errors.host}>
          <input value={form.host} onChange={(event) => set("host", event.target.value)} />
        </Field>
        <Field label="Database" error={errors.database}>
          <input value={form.database} onChange={(event) => set("database", event.target.value)} />
        </Field>
        <Field label="User" error={errors.username}>
          <input value={form.username} onChange={(event) => set("username", event.target.value)} />
        </Field>
        <Field
          label="Password"
          hint={row ? "Leave empty to keep the stored password." : "Stored encrypted. Never shown again."}
          error={errors.password}
          wide
        >
          <input
            type="password"
            autoComplete="new-password"
            value={form.password}
            placeholder={row?.password_set ? "•••••••• set" : ""}
            onChange={(event) => set("password", event.target.value)}
          />
        </Field>
        <Field
          label="Tool path"
          hint={
            form.engine === "oracle"
              ? "Optional. Exact expdp path. Else set DBMON_ORACLE_HOME_<version>."
              : form.engine === "sqlserver"
                ? "Optional. Exact sqlcmd path. Else set DBMON_MSSQL_SQLCMD_PATH."
                : form.engine === "mysql" || form.engine === "mariadb"
                  ? "Optional. Exact mysql path. Else set DBMON_MYSQL_CLIENT_PATH."
                  : form.engine === "mongodb"
                    ? "Optional. Exact mongosh path. Else set DBMON_MONGO_SHELL_PATH."
                    : "Optional. Exact pg_dump path for this version."
          }
          error={errors.tool_path}
          wide
        >
          <input
            className="mono"
            value={form.tool_path}
            onChange={(event) => set("tool_path", event.target.value)}
          />
        </Field>
        {form.engine !== "sqlserver" &&
          form.engine !== "mysql" &&
          form.engine !== "mariadb" &&
          form.engine !== "mongodb" && (
          <Field label="TLS mode" hint="Optional. For example require or verify-full." error={errors.sslmode}>
            <select value={form.sslmode} onChange={(event) => set("sslmode", event.target.value)}>
              <option value="">default</option>
              <option value="disable">disable</option>
              <option value="allow">allow</option>
              <option value="prefer">prefer</option>
              <option value="require">require</option>
              <option value="verify-ca">verify-ca</option>
              <option value="verify-full">verify-full</option>
            </select>
          </Field>
        )}
        <Field label="Restore test target" hint="Allows approved restores onto this server.">
          <input
            type="checkbox"
            checked={form.is_scratch}
            onChange={(event) => set("is_scratch", event.target.checked)}
          />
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
          {busy ? "Saving…" : row ? "Save changes" : "Add server"}
        </button>
      </div>
    </form>
  );
}

export function ServersTab() {
  const { can } = useRole();
  const [servers, setServers] = useState<Server[]>([]);
  const [editor, setEditor] = useState<Editor<Server>>({ mode: "closed" });
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [results, setResults] = useState<Record<number, TestResult>>({});
  const [testing, setTesting] = useState<number | null>(null);

  const runTest = async (row: Server) => {
    setTesting(row.id);
    try {
      const result = await testServer(row.id);
      setResults((current) => ({ ...current, [row.id]: result }));
      load();
    } catch (failure) {
      setResults((current) => ({
        ...current,
        [row.id]: { ok: false, message: messageOf(failure) },
      }));
    } finally {
      setTesting(null);
    }
  };

  const load = () => {
    fetchServers()
      .then(setServers)
      .catch((reason: unknown) => setError(messageOf(reason)));
  };

  useEffect(load, []);

  const remove = async (row: Server) => {
    if (!window.confirm(`Delete server ${row.name}?`)) {
      return;
    }
    setError(null);
    try {
      await deleteServer(row.id);
      load();
      setNotice(`${row.name} deleted.`);
    } catch (failure) {
      const errors = fieldErrorsOf(failure);
      setError(errors.server ?? errors.form ?? "Delete failed.");
    }
  };

  return (
    <div className={editor.mode === "closed" ? "layout single" : "layout"}>
      <section className="panel">
        <div className="panel-head">
          <h3>Source servers</h3>
          {can("manage") && (
            <button className="primary" onClick={() => setEditor({ mode: "new" })}>
              Add server
            </button>
          )}
        </div>
        <p className="panel-hint">
          Each server is one database DBMON copies. Passwords are encrypted and never returned.
        </p>
        {error && <p className="error">{error}</p>}
        {notice && <p className="notice">{notice}</p>}
        {servers.length === 0 ? (
          <p className="empty">
            No servers yet. Add the first database to back up with the button above.
          </p>
        ) : (
          <ul className="rows">
            {servers.map((row) => (
              <li key={row.id} className="row">
                <div className="row-main">
                  <div className="row-title">
                    <strong>{row.name}</strong>
                    <span className="pill quiet">{row.version_label || row.version}</span>
                    <StatePill ok={row.password_set} label={row.password_set ? "password set" : "no password"} />
                    {!row.write_support && <StatePill ok={false} label="read-only" />}
                    {!row.enabled && <StatePill ok={false} label="disabled" />}
                  </div>
                  <p className="row-meta mono">
                    {row.engine} {row.version} · {row.username || "no user"}@{row.host}:{row.port}/
                    {row.database}
                  </p>
                  {row.detected_version && (
                    <p className="row-meta mono">detected version {row.detected_version}</p>
                  )}
                  {row.engine !== "postgresql" && row.unsupported.length > 0 && (
                    <p className="row-meta">Not supported: {row.unsupported.join("; ")}</p>
                  )}
                  {results[row.id] && (
                    <p className={results[row.id].ok ? "probe ok" : "probe bad"}>
                      <span className="dot" />
                      {results[row.id].message}
                    </p>
                  )}
                </div>
                <div className="row-actions">
                  {can("manage") && (
                    <>
                      <button
                        className="ghost"
                        onClick={() => void runTest(row)}
                        disabled={testing === row.id || !row.password_set}
                      >
                        {testing === row.id ? "Testing…" : "Test connection"}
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
      {editor.mode !== "closed" && (
        <ServerEditor
          key={editor.mode === "edit" ? editor.row.id : "new"}
          editor={editor}
          onClose={() => setEditor({ mode: "closed" })}
          onSaved={load}
        />
      )}
    </div>
  );
}

/* ------------------------------------------------------------- destinations */

interface DestinationFormState {
  name: string;
  kind: "local" | "sftp" | "s3";
  path: string;
  host: string;
  port: string;
  username: string;
  key_file: string;
  host_key_fingerprint: string;
  bucket: string;
  endpoint_url: string;
  region: string;
  path_style: boolean;
  min_free_percent: string;
  secret: string;
  enabled: boolean;
}

function emptyDestination(): DestinationFormState {
  return {
    name: "",
    kind: "sftp",
    path: "",
    host: "",
    port: "22",
    username: "",
    key_file: "",
    host_key_fingerprint: "",
    bucket: "",
    endpoint_url: "",
    region: "",
    path_style: false,
    min_free_percent: "10",
    secret: "",
    enabled: true,
  };
}

function destinationFormState(row: Destination): DestinationFormState {
  return {
    name: row.name,
    kind: row.kind,
    path: row.path,
    host: row.host,
    port: String(row.port),
    username: row.username,
    key_file: row.key_file,
    host_key_fingerprint: row.host_key_fingerprint,
    bucket: row.bucket,
    endpoint_url: row.endpoint_url,
    region: row.region,
    path_style: row.path_style,
    min_free_percent: String(row.min_free_percent),
    secret: "",
    enabled: row.enabled,
  };
}

function toDestinationInput(form: DestinationFormState): DestinationInput {
  return {
    name: form.name.trim(),
    kind: form.kind,
    path: form.path.trim(),
    host: form.host.trim(),
    port: Number(form.port),
    username: form.username.trim(),
    key_file: form.key_file.trim(),
    host_key_fingerprint: form.host_key_fingerprint.trim(),
    bucket: form.bucket.trim(),
    endpoint_url: form.endpoint_url.trim(),
    region: form.region.trim(),
    path_style: form.path_style,
    min_free_percent: Number(form.min_free_percent),
    enabled: form.enabled,
    ...(form.secret ? { secret: form.secret } : {}),
  };
}

function DestinationEditor({
  editor,
  onClose,
  onSaved,
}: {
  editor: Editor<Destination>;
  onClose: () => void;
  onSaved: () => void;
}) {
  const row = editor.mode === "edit" ? editor.row : null;
  const [form, setForm] = useState<DestinationFormState>(
    row ? destinationFormState(row) : emptyDestination(),
  );
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setForm(row ? destinationFormState(row) : emptyDestination());
    setErrors({});
  }, [row]);

  const set = <K extends keyof DestinationFormState>(key: K, value: DestinationFormState[K]) =>
    setForm((current) => ({ ...current, [key]: value }));

  const submit = async () => {
    setBusy(true);
    setErrors({});
    try {
      if (row) {
        await updateDestination(row.id, toDestinationInput(form));
      } else {
        await createDestination(toDestinationInput(form));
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
        <h3>{row ? `Edit ${row.name}` : "Add a destination"}</h3>
        <button type="button" className="ghost" onClick={onClose}>
          Close
        </button>
      </div>
      {errors.form && <p className="error">{errors.form}</p>}
      <div className="grid">
        <Field label="Name" hint="Shown in the job dropdown." error={errors.name}>
          <input value={form.name} onChange={(event) => set("name", event.target.value)} />
        </Field>
        <Field label="Kind" error={errors.kind}>
          <select
            value={form.kind}
            onChange={(event) => set("kind", event.target.value as DestinationFormState["kind"])}
          >
            <option value="local">Local directory</option>
            <option value="sftp">SFTP</option>
            <option value="s3">S3 or MinIO</option>
          </select>
        </Field>
        {form.kind === "local" && (
          <Field
            label="Directory"
            hint="Absolute path on the DBMON host."
            error={errors.path}
            wide
          >
            <input
              className="mono"
              value={form.path}
              onChange={(event) => set("path", event.target.value)}
            />
          </Field>
        )}
        {form.kind === "sftp" && (
          <>
            <Field label="Host" error={errors.host}>
              <input value={form.host} onChange={(event) => set("host", event.target.value)} />
            </Field>
            <Field label="Port" error={errors.port}>
              <input
                inputMode="numeric"
                value={form.port}
                onChange={(event) => set("port", event.target.value)}
              />
            </Field>
            <Field label="User" error={errors.username}>
              <input value={form.username} onChange={(event) => set("username", event.target.value)} />
            </Field>
            <Field label="Remote base path" hint="Folder for artifacts." error={errors.path}>
              <input
                className="mono"
                value={form.path}
                onChange={(event) => set("path", event.target.value)}
              />
            </Field>
            <Field
              label="Password"
              hint={row?.secret_set ? "Stored. Leave empty to keep it." : "Stored encrypted."}
              error={errors.secret}
              wide
            >
              <input
                type="password"
                autoComplete="new-password"
                value={form.secret}
                placeholder={row?.secret_set ? "•••••••• set" : ""}
                onChange={(event) => set("secret", event.target.value)}
              />
            </Field>
            <Field label="Key file path" hint="Optional. A private key on the DBMON host." error={errors.key_file} wide>
              <input
                className="mono"
                value={form.key_file}
                onChange={(event) => set("key_file", event.target.value)}
              />
            </Field>
            <Field
              label="Host key fingerprint"
              hint="Optional. Example: SHA256:abc… Pins the server key."
              error={errors.host_key_fingerprint}
              wide
            >
              <input
                className="mono"
                value={form.host_key_fingerprint}
                onChange={(event) => set("host_key_fingerprint", event.target.value)}
              />
            </Field>
          </>
        )}
        {form.kind === "s3" && (
          <>
            <Field label="Bucket" error={errors.bucket}>
              <input value={form.bucket} onChange={(event) => set("bucket", event.target.value)} />
            </Field>
            <Field label="Prefix" hint="Folder inside the bucket." error={errors.path}>
              <input
                className="mono"
                value={form.path}
                onChange={(event) => set("path", event.target.value)}
              />
            </Field>
            <Field label="Endpoint URL" hint="Empty for Amazon S3. Set it for MinIO." error={errors.endpoint_url} wide>
              <input
                className="mono"
                value={form.endpoint_url}
                onChange={(event) => set("endpoint_url", event.target.value)}
              />
            </Field>
            <Field label="Region" error={errors.region}>
              <input value={form.region} onChange={(event) => set("region", event.target.value)} />
            </Field>
            <Field label="Access key id" error={errors.username}>
              <input value={form.username} onChange={(event) => set("username", event.target.value)} />
            </Field>
            <Field
              label="Secret access key"
              hint={row?.secret_set ? "Stored. Leave empty to keep it." : "Stored encrypted."}
              error={errors.secret}
            >
              <input
                type="password"
                autoComplete="new-password"
                value={form.secret}
                placeholder={row?.secret_set ? "•••••••• set" : ""}
                onChange={(event) => set("secret", event.target.value)}
              />
            </Field>
            <Field label="Path-style URLs" hint="Use for MinIO and most private servers.">
              <input
                type="checkbox"
                checked={form.path_style}
                onChange={(event) => set("path_style", event.target.checked)}
              />
            </Field>
          </>
        )}
        <Field
          label="Alert below free %"
          hint="0 turns the threshold off. A crossing sends one storage alert."
          error={errors.min_free_percent}
        >
          <input
            inputMode="numeric"
            value={form.min_free_percent}
            onChange={(event) => set("min_free_percent", event.target.value)}
          />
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
          {busy ? "Saving…" : row ? "Save changes" : "Add destination"}
        </button>
      </div>
    </form>
  );
}

function JobRemoteRow({
  job,
  destinations,
  onSaved,
}: {
  job: Job;
  destinations: Destination[];
  onSaved: () => void;
}) {
  const { can } = useRole();
  const [value, setValue] = useState(job.remote_destination_id ?? "");
  const [error, setError] = useState<string | null>(null);

  const save = async (next: string) => {
    setValue(next);
    setError(null);
    try {
      await setJobRemote(job.id, next ? Number(next) : null);
      onSaved();
    } catch (failure) {
      setError(messageOf(failure));
    }
  };

  return (
    <li className="row">
      <div className="row-main">
        <div className="row-title">
          <strong>{job.name}</strong>
        </div>
        <p className="row-meta">Remote copy after the local copy is verified.</p>
        {error && <p className="field-error">{error}</p>}
      </div>
      <div className="row-actions">
        {can("manage") ? (
          <select value={value} onChange={(event) => void save(event.target.value)}>
            <option value="">No remote copy</option>
            {destinations.map((destination) => (
              <option key={destination.id} value={destination.id}>
                {destination.name}
              </option>
            ))}
          </select>
        ) : (
          <span className="row-sub">
            {destinations.find((item) => item.id === job.remote_destination_id)?.name ??
              "No remote copy"}
          </span>
        )}
      </div>
    </li>
  );
}

export function DestinationsTab() {
  const { can } = useRole();
  const [destinations, setDestinations] = useState<Destination[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [editor, setEditor] = useState<Editor<Destination>>({ mode: "closed" });
  const [results, setResults] = useState<Record<number, TestResult>>({});
  const [testing, setTesting] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = () => {
    Promise.all([fetchDestinations(), fetchJobs()])
      .then(([destinationData, jobData]) => {
        setDestinations(destinationData);
        setJobs(jobData);
      })
      .catch((reason: unknown) => setError(messageOf(reason)));
  };

  useEffect(load, []);

  const runTest = async (row: Destination) => {
    setTesting(row.id);
    try {
      const result = await testDestination(row.id);
      setResults((current) => ({ ...current, [row.id]: result }));
    } catch (failure) {
      setResults((current) => ({
        ...current,
        [row.id]: { ok: false, message: messageOf(failure) },
      }));
    } finally {
      setTesting(null);
    }
  };

  const remove = async (row: Destination) => {
    if (!window.confirm(`Delete destination ${row.name}?`)) {
      return;
    }
    setError(null);
    try {
      await deleteDestination(row.id);
      load();
    } catch (failure) {
      const errors = fieldErrorsOf(failure);
      setError(errors.destination ?? errors.form ?? "Delete failed.");
    }
  };

  return (
    <div className="stack">
      <section className="panel">
        <div className="panel-head">
          <h3>Remote copies per job</h3>
        </div>
        <p className="panel-hint">
          A job copies its artifact here after the local copy and manifest are healthy.
        </p>
        {jobs.length === 0 ? (
          <p className="empty">
            No backup jobs yet. Create a job first to choose a remote copy for it.
          </p>
        ) : (
          <ul className="rows">
            {jobs.map((job) => (
              <JobRemoteRow
                key={`${job.id}-${job.remote_destination_id ?? "none"}`}
                job={job}
                destinations={destinations}
                onSaved={load}
              />
            ))}
          </ul>
        )}
      </section>

      <div className={editor.mode === "closed" ? "layout single" : "layout"}>
        <section className="panel">
          <div className="panel-head">
            <h3>Storage destinations</h3>
            {can("manage") && (
              <button className="primary" onClick={() => setEditor({ mode: "new" })}>
                Add destination
              </button>
            )}
          </div>
          <p className="panel-hint">
            The second server, an S3 bucket or a local folder. Passwords and keys are encrypted.
          </p>
          {error && <p className="error">{error}</p>}
          {destinations.length === 0 ? (
            <p className="empty">
            No destinations yet. Add one above to keep a second copy.
          </p>
          ) : (
            <ul className="rows">
              {destinations.map((row) => {
                const result = results[row.id];
                return (
                  <li key={row.id} className="row">
                    <div className="row-main">
                      <div className="row-title">
                        <strong>{row.name}</strong>
                        <span className="pill quiet">{row.kind}</span>
                        <StatePill
                          ok={row.secret_set || row.kind === "local"}
                          label={
                            row.kind === "local"
                              ? "no secret"
                              : row.secret_set
                                ? "secret set"
                                : "no secret"
                          }
                        />
                      </div>
                      <p className="row-meta mono">
                        {row.kind === "local" && row.path}
                        {row.kind === "sftp" &&
                          `${row.username || "user"}@${row.host}:${row.port}${row.path || "/"}`}
                        {row.kind === "s3" &&
                          `s3://${row.bucket}/${row.path}${row.endpoint_url ? ` · ${row.endpoint_url}` : ""}`}
                      </p>
                      {result && (
                        <p className={result.ok ? "probe ok" : "probe bad"}>
                          <span className="dot" />
                          {result.message}
                        </p>
                      )}
                    </div>
                    <div className="row-actions">
                      {can("manage") && (
                        <>
                          <button
                            className="ghost"
                            onClick={() => void runTest(row)}
                            disabled={testing === row.id}
                          >
                            {testing === row.id ? "Testing…" : "Test connection"}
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
                );
              })}
            </ul>
          )}
        </section>
        {editor.mode !== "closed" && (
          <DestinationEditor
            key={editor.mode === "edit" ? editor.row.id : "new"}
            editor={editor}
            onClose={() => setEditor({ mode: "closed" })}
            onSaved={load}
          />
        )}
      </div>
    </div>
  );
}

/* ----------------------------------------------------------------- alerts */

export function AlertsTab() {
  const [status, setStatus] = useState<TelegramStatus | null>(null);
  const [token, setToken] = useState("");
  const [chatId, setChatId] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    fetchTelegram()
      .then((current) => {
        setStatus(current);
        setEnabled(current.enabled);
      })
      .catch((reason: unknown) => setError(messageOf(reason)));
  }, []);

  const save = async () => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const current = await saveTelegram({
        enabled,
        ...(token ? { bot_token: token.trim() } : {}),
        ...(chatId ? { chat_id: chatId.trim() } : {}),
      });
      setStatus(current);
      setToken("");
      setChatId("");
      setNotice("Saved. The token and chat id are never shown again.");
    } catch (failure) {
      const errors = fieldErrorsOf(failure);
      setError(errors.bot_token ?? errors.chat_id ?? errors.form ?? "Save failed.");
    } finally {
      setBusy(false);
    }
  };

  const sendTest = async () => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const result = await testTelegram();
      if (result.ok) {
        setNotice(result.message);
      } else {
        setError(result.message);
      }
    } catch (failure) {
      setError(messageOf(failure));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="stack">
      <section className="panel">
        <div className="panel-head">
          <h3>Telegram alerts</h3>
          <StatePill
            ok={Boolean(status?.configured)}
            label={status?.configured ? "configured" : "not configured"}
          />
        </div>
        <p className="panel-hint">
          One message for a failed backup, a failed restore test or a missing remote copy. Each
          failure is sent once. The bot token and chat id are stored encrypted and never returned.
        </p>
        {error && <p className="error">{error}</p>}
        {notice && <p className="notice">{notice}</p>}
        <form
          className="editor"
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
        >
          <div className="grid">
            <Field
              label="Bot token"
              hint={
                status?.configured
                  ? "Stored. Leave empty to keep it."
                  : "From @BotFather, for example 123456:ABC-DEF."
              }
              wide
            >
              <input
                type="password"
                autoComplete="new-password"
                value={token}
                placeholder={status?.configured ? "•••••••• set" : ""}
                onChange={(event) => setToken(event.target.value)}
              />
            </Field>
            <Field
              label="Group chat id"
              hint="For example -1001234567890. Leave empty to keep the stored id."
              wide
            >
              <input
                className="mono"
                value={chatId}
                placeholder={status?.configured ? "stored" : ""}
                onChange={(event) => setChatId(event.target.value)}
              />
            </Field>
            <Field label="Enabled">
              <input
                type="checkbox"
                checked={enabled}
                onChange={(event) => setEnabled(event.target.checked)}
              />
            </Field>
          </div>
          <div className="editor-actions">
            <button type="submit" className="primary" disabled={busy}>
              {busy ? "Saving…" : "Save alerts"}
            </button>
            <button
              type="button"
              className="ghost"
              disabled={busy || !status?.configured}
              onClick={() => void sendTest()}
            >
              Send test message
            </button>
          </div>
        </form>
      </section>
      <PushAlerts />
      <EmailAlerts />
      <WebhookAlerts />
      <SmsAlerts />
    </div>
  );
}

function PushAlerts() {
  const [status, setStatus] = useState<PushStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = () => {
    fetchPush()
      .then(setStatus)
      .catch((reason: unknown) => setError(messageOf(reason)));
  };

  useEffect(load, []);

  const sendTest = async () => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const result = await testPush();
      if (result.ok) {
        setNotice(result.message);
      } else {
        setError(result.message);
      }
      load();
    } catch (failure) {
      setError(messageOf(failure));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel">
      <div className="panel-head">
        <h3>Phone notifications</h3>
        <StatePill
          ok={Boolean(status?.configured)}
          label={status?.configured ? "configured" : "not configured"}
        />
      </div>
      <p className="panel-hint">
        Web Push sends each alert to the phones that opened /m/ and allowed notifications. The
        keys stay in the environment file and are never shown here.
      </p>
      {error && <p className="error">{error}</p>}
      {notice && <p className="notice">{notice}</p>}
      <p className="panel-hint">
        Subscribed phones: {status ? status.subscriptions : "—"}. A phone that fails three
        deliveries is disabled.
      </p>
      <div className="editor-actions">
        <button
          type="button"
          className="ghost"
          disabled={busy || !status?.configured || status.subscriptions === 0}
          onClick={() => void sendTest()}
        >
          Send test notification
        </button>
      </div>
    </section>
  );
}

function EmailAlerts() {
  const [status, setStatus] = useState<EmailStatus | null>(null);
  const [form, setForm] = useState({
    host: "",
    port: "587",
    username: "",
    password: "",
    from_address: "",
    to_address: "",
    use_tls: true,
    enabled: true,
  });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const load = () => {
    fetchEmail()
      .then((current) => {
        setStatus(current);
        setForm({
          host: current.host,
          port: String(current.port),
          username: current.username,
          password: "",
          from_address: current.from_address,
          to_address: current.to_address,
          use_tls: current.use_tls,
          enabled: current.enabled,
        });
      })
      .catch((reason: unknown) => setErrors({ form: messageOf(reason) }));
  };

  useEffect(load, []);

  const set = (key: keyof typeof form, value: string | boolean) =>
    setForm((current) => ({ ...current, [key]: value }));

  const save = async () => {
    setBusy(true);
    setErrors({});
    setNotice(null);
    try {
      const current = await saveEmail({
        ...form,
        port: Number(form.port),
        ...(form.password ? { password: form.password } : {}),
      });
      setStatus(current);
      setForm((value) => ({ ...value, password: "" }));
      setNotice("Email settings saved. The password is never shown again.");
    } catch (failure) {
      setErrors(fieldErrorsOf(failure));
    } finally {
      setBusy(false);
    }
  };

  const test = async () => {
    setBusy(true);
    setErrors({});
    setNotice(null);
    try {
      const result = await testEmail();
      if (result.ok) {
        setNotice(result.message);
      } else {
        setErrors({ form: result.message });
      }
    } catch (failure) {
      setErrors(fieldErrorsOf(failure));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel">
      <div className="panel-head">
        <h3>Email alerts</h3>
        <StatePill
          ok={Boolean(status?.configured)}
          label={status?.configured ? "configured" : "not configured"}
        />
      </div>
      <p className="panel-hint">
        SMTP mail for the same events as Telegram. The password is stored encrypted and never
        returned.
      </p>
      {errors.form && <p className="error">{errors.form}</p>}
      {notice && <p className="notice">{notice}</p>}
      <form
        className="editor"
        onSubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <div className="grid">
          <Field label="SMTP host" error={errors.host}>
            <input value={form.host} onChange={(event) => set("host", event.target.value)} />
          </Field>
          <Field label="Port" error={errors.port}>
            <input
              inputMode="numeric"
              value={form.port}
              onChange={(event) => set("port", event.target.value)}
            />
          </Field>
          <Field label="User" error={errors.username}>
            <input
              value={form.username}
              onChange={(event) => set("username", event.target.value)}
            />
          </Field>
          <Field
            label="Password"
            hint={status?.password_set ? "Stored. Leave empty to keep it." : "Stored encrypted."}
            error={errors.password}
          >
            <input
              type="password"
              autoComplete="new-password"
              value={form.password}
              placeholder={status?.password_set ? "•••••••• set" : ""}
              onChange={(event) => set("password", event.target.value)}
            />
          </Field>
          <Field label="From address" error={errors.from_address}>
            <input
              value={form.from_address}
              onChange={(event) => set("from_address", event.target.value)}
            />
          </Field>
          <Field label="To address" error={errors.to_address}>
            <input
              value={form.to_address}
              onChange={(event) => set("to_address", event.target.value)}
            />
          </Field>
          <Field label="TLS" hint="Use STARTTLS on the SMTP connection.">
            <input
              type="checkbox"
              checked={form.use_tls}
              onChange={(event) => set("use_tls", event.target.checked)}
            />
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
            {busy ? "Saving…" : "Save email"}
          </button>
          <button
            type="button"
            className="ghost"
            disabled={busy || !status?.configured}
            onClick={() => void test()}
          >
            Send test email
          </button>
        </div>
      </form>
    </section>
  );
}

function WebhookAlerts() {
  const [status, setStatus] = useState<WebhookStatus | null>(null);
  const [url, setUrl] = useState("");
  const [secret, setSecret] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    fetchWebhook()
      .then((current) => {
        setStatus(current);
        setUrl(current.url);
        setEnabled(current.enabled);
      })
      .catch((reason: unknown) => setErrors({ form: messageOf(reason) }));
  }, []);

  const save = async () => {
    setBusy(true);
    setErrors({});
    setNotice(null);
    try {
      const current = await saveWebhook({
        url,
        enabled,
        ...(secret ? { secret } : {}),
      });
      setStatus(current);
      setSecret("");
      setNotice("Webhook saved. The shared secret is never shown again.");
    } catch (failure) {
      setErrors(fieldErrorsOf(failure));
    } finally {
      setBusy(false);
    }
  };

  const test = async () => {
    setBusy(true);
    setErrors({});
    setNotice(null);
    try {
      const result = await testWebhook();
      if (result.ok) {
        setNotice(result.message);
      } else {
        setErrors({ form: result.message });
      }
    } catch (failure) {
      setErrors(fieldErrorsOf(failure));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel">
      <div className="panel-head">
        <h3>Webhook alerts</h3>
        <StatePill
          ok={Boolean(status?.configured)}
          label={status?.configured ? "configured" : "not configured"}
        />
      </div>
      <p className="panel-hint">
        DBMON posts a small JSON body to this URL. With a shared secret it adds an
        X-DBMON-Signature header. One retry, then the channel fails alone.
      </p>
      {errors.form && <p className="error">{errors.form}</p>}
      {notice && <p className="notice">{notice}</p>}
      <form
        className="editor"
        onSubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <div className="grid">
          <Field label="URL" error={errors.url} wide>
            <input
              className="mono"
              value={url}
              onChange={(event) => setUrl(event.target.value)}
            />
          </Field>
          <Field
            label="Shared secret"
            hint={status?.secret_set ? "Stored. Leave empty to keep it." : "Optional. Stored encrypted."}
            error={errors.secret}
            wide
          >
            <input
              type="password"
              autoComplete="new-password"
              value={secret}
              placeholder={status?.secret_set ? "•••••••• set" : ""}
              onChange={(event) => setSecret(event.target.value)}
            />
          </Field>
          <Field label="Enabled">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(event) => setEnabled(event.target.checked)}
            />
          </Field>
        </div>
        <div className="editor-actions">
          <button type="submit" className="primary" disabled={busy}>
            {busy ? "Saving…" : "Save webhook"}
          </button>
          <button
            type="button"
            className="ghost"
            disabled={busy || !status?.configured}
            onClick={() => void test()}
          >
            Send test webhook
          </button>
        </div>
      </form>
    </section>
  );
}

function SmsAlerts() {
  const [status, setStatus] = useState<SmsStatus | null>(null);
  const [driver, setDriver] = useState("generic_http");
  const [credentials, setCredentials] = useState("");
  const [enabled, setEnabled] = useState(false);
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    fetchSms()
      .then((current) => {
        setStatus(current);
        setDriver(current.driver || "generic_http");
        setEnabled(current.enabled);
      })
      .catch((reason: unknown) => setErrors({ form: messageOf(reason) }));
  }, []);

  const save = async () => {
    setBusy(true);
    setErrors({});
    setNotice(null);
    if (credentials.trim()) {
      try {
        const parsed = JSON.parse(credentials);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
          throw new Error("The credentials must be a JSON object.");
        }
      } catch (failure) {
        setErrors({ credentials: messageOf(failure) });
        setBusy(false);
        return;
      }
    }
    try {
      const current = await saveSms({
        driver,
        enabled,
        ...(credentials ? { credentials } : {}),
      });
      setStatus(current);
      setCredentials("");
      setNotice("SMS settings saved. The JSON credentials are never shown again.");
    } catch (failure) {
      setErrors(fieldErrorsOf(failure));
    } finally {
      setBusy(false);
    }
  };

  const sendTest = async () => {
    setBusy(true);
    setErrors({});
    setNotice(null);
    try {
      const result = await testSms();
      if (result.ok) {
        setNotice(result.message);
      } else {
        setErrors({ form: result.message });
      }
    } catch (failure) {
      setErrors(fieldErrorsOf(failure));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel">
      <div className="panel-head">
        <h3>SMS alerts</h3>
        <StatePill
          ok={Boolean(status?.configured)}
          label={
            status?.configured
              ? status.enabled
                ? "configured"
                : "disabled"
              : "not configured"
          }
        />
      </div>
      <p className="panel-hint">
        SMS is off by default. The generic HTTP driver needs one JSON object with the panel URL,
        method, parameters and success check. The object is encrypted and never shown again.
      </p>
      {errors.form && <p className="error">{errors.form}</p>}
      {notice && <p className="notice">{notice}</p>}
      <form
        className="editor"
        onSubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <div className="grid">
          <Field
            label="Driver"
            hint="The shipped driver is generic_http. Leave empty to turn SMS off."
            error={errors.driver}
          >
            <input
              className="mono"
              value={driver}
              onChange={(event) => setDriver(event.target.value)}
            />
          </Field>
          <Field label="Enabled">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(event) => setEnabled(event.target.checked)}
            />
          </Field>
          <Field
            label="Credentials (JSON)"
            hint={
              status?.secret_set
                ? "Stored. Leave empty to keep it."
                : 'For example {"url": "https://sms.example.com/send", "method": "POST", "params": {"message": "{message}"}}'
            }
            error={errors.credentials}
            wide
          >
            <textarea
              className="mono"
              rows={7}
              value={credentials}
              placeholder={status?.secret_set ? "•••••••• set" : ""}
              onChange={(event) => setCredentials(event.target.value)}
            />
          </Field>
        </div>
        <div className="editor-actions">
          <button type="submit" className="primary" disabled={busy}>
            {busy ? "Saving…" : "Save SMS"}
          </button>
          <button
            type="button"
            className="ghost"
            disabled={busy || !status?.configured || !status.enabled}
            onClick={() => void sendTest()}
          >
            Send test message
          </button>
        </div>
      </form>
    </section>
  );
}
