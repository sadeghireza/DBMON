import { useCallback, useEffect, useRef, useState } from "react";
import { formatBytes, formatDuration, formatTime } from "../src/format";

/* ------------------------------------------------------------------- types */

interface Session {
  username: string;
  totp_enabled: boolean;
  role: string;
}

interface MobileRun {
  id: number;
  started_at: string;
  finished_at: string | null;
  duration_seconds: number | null;
  size_bytes: number | null;
  status: string;
  error: string | null;
}

interface MobileJob {
  id: number;
  name: string;
  server_name: string;
  enabled: boolean;
  schedule_cron: string;
  last_status: string;
  last_run_at: string | null;
  last_size_bytes: number | null;
  failed_24h: number;
}

interface MobileDestination {
  id: number;
  name: string;
  kind: string;
  enabled: boolean;
  last_remote_status: string;
  jobs: number;
}

interface Overview {
  generated_at: string;
  total_size_bytes: number;
  failed_24h: number;
  jobs: MobileJob[];
  destinations: MobileDestination[];
}

interface JobDetail {
  job: MobileJob;
  runs: MobileRun[];
}

interface AlertRow {
  id: number;
  kind: string;
  job: string;
  time?: string;
  occurred_at?: string;
  text: string;
}

type Screen = "overview" | "jobs" | "alerts" | "job";

const FAILED = new Set(["failed", "timed_out"]);
const OK = new Set(["succeeded", "verified", "verified_remote"]);

class ApiFailure extends Error {}

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const { headers, ...rest } = init ?? {};
  const response = await fetch(path, {
    credentials: "same-origin",
    ...rest,
    headers: { "Content-Type": "application/json", ...((headers ?? {}) as Record<string, string>) },
  });
  if (!response.ok) {
    let message = `Request failed (${response.status}).`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === "string") {
        message = body.detail;
      } else if (Array.isArray(body.detail) && body.detail[0]?.msg) {
        message = String((body.detail[0] as { msg: string }).msg);
      }
    } catch {
      // Keep the status message.
    }
    throw new ApiFailure(message);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

function statusClass(status: string): string {
  if (OK.has(status)) return "m-pill m-ok";
  if (FAILED.has(status)) return "m-pill m-bad";
  if (!status) return "m-pill m-quiet";
  return "m-pill m-warn";
}

function statusLabel(status: string): string {
  return status ? status.replace(/_/g, " ") : "no run";
}

function defaultDeviceName(): string {
  const ua = navigator.userAgent;
  if (/iPhone/.test(ua)) return "iPhone";
  if (/iPad/.test(ua)) return "iPad";
  if (/Android/.test(ua)) return "Android phone";
  return "Phone";
}

/* ------------------------------------------------------------------- login */

function LoginScreen({ onSignedIn }: { onSignedIn: (session: Session) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [device, setDevice] = useState(defaultDeviceName());
  const [code, setCode] = useState("");
  const [needCode, setNeedCode] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const result = await api<{
        username?: string | null;
        csrf_token?: string | null;
        totp_enabled?: boolean;
        totp_required?: boolean;
        role?: string | null;
      }>("/api/auth/login", {
        method: "POST",
        headers: { "X-DBMON-Client": "mobile" },
        body: JSON.stringify({
          username: username.trim(),
          password,
          device_name: device.trim(),
          ...(needCode ? { totp_code: code.trim() } : {}),
        }),
      });
      if (result.totp_required) {
        setNeedCode(true);
        return;
      }
      if (!result.username) {
        setError("The server did not start a session.");
        return;
      }
      onSignedIn({
        username: result.username,
        totp_enabled: Boolean(result.totp_enabled),
        role: result.role ?? "viewer",
      });
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="m-login">
      <header className="m-brand">
        <span className="m-mark">DBMON</span>
        <span className="m-brand-name">Read-only phone app</span>
      </header>
      <section className="m-card">
        <h1 className="m-title">Sign in</h1>
        <p className="m-hint">
          {needCode
            ? "Enter the 6-digit code from your authenticator app."
            : "The same account as the desktop panel."}
        </p>
        {error && <p className="m-error">{error}</p>}
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <label className="m-field">
            <span>User</span>
            <input
              autoComplete="username"
              value={username}
              onChange={(event) => setUsername(event.target.value)}
            />
          </label>
          <label className="m-field">
            <span>Password</span>
            <input
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
          </label>
          <label className="m-field">
            <span>Device name</span>
            <input
              value={device}
              maxLength={80}
              onChange={(event) => setDevice(event.target.value)}
            />
          </label>
          {needCode && (
            <label className="m-field">
              <span>Code</span>
              <input
                inputMode="numeric"
                autoComplete="one-time-code"
                maxLength={6}
                value={code}
                onChange={(event) => setCode(event.target.value)}
              />
            </label>
          )}
          <button type="submit" className="m-primary" disabled={busy}>
            {busy ? "Checking…" : needCode ? "Verify code" : "Sign in"}
          </button>
        </form>
      </section>
      <p className="m-foot">The phone app can read only. Use the desktop panel to change anything.</p>
    </main>
  );
}

/* ------------------------------------------------------------------ pieces */

function StatusPill({ status }: { status: string }) {
  return <span className={statusClass(status)}>{statusLabel(status)}</span>;
}

function Empty({ children }: { children: string }) {
  return <p className="m-empty">{children}</p>;
}

/* ------------------------------------------------------------------ router */

export function MobileApp() {
  const [session, setSession] = useState<Session | null>(null);
  const [checking, setChecking] = useState(true);
  const [screen, setScreen] = useState<Screen>("overview");
  const [jobId, setJobId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadSession = useCallback(async () => {
    try {
      const current = await api<{ username: string; totp_enabled: boolean; role: string }>(
        "/api/auth/session",
      );
      setSession({
        username: current.username,
        totp_enabled: current.totp_enabled,
        role: current.role,
      });
    } catch {
      setSession(null);
    } finally {
      setChecking(false);
    }
  }, []);

  useEffect(() => {
    void loadSession();
  }, [loadSession]);

  if (checking) {
    return <main className="m-login">{<p className="m-hint">Loading…</p>}</main>;
  }
  if (!session) {
    return (
      <LoginScreen
        onSignedIn={(next) => {
          setSession(next);
          setError(null);
        }}
      />
    );
  }

  const openJob = (id: number) => {
    setJobId(id);
    setScreen("job");
  };

  return (
    <div className="m-shell">
      <header className="m-top">
        <span className="m-mark">DBMON</span>
        <span className="m-top-name">{session.username}</span>
        <span className="m-pill m-quiet">{session.role}</span>
        <button
          type="button"
          className="m-link"
          onClick={() => {
            void api("/api/auth/logout", { method: "POST" }).finally(() => setSession(null));
          }}
        >
          Sign out
        </button>
      </header>
      <main className="m-main">
        {error && <p className="m-error">{error}</p>}
        {screen === "overview" && <OverviewScreen onOpenJob={openJob} onError={setError} />}
        {screen === "jobs" && <JobsScreen onOpenJob={openJob} onError={setError} />}
        {screen === "job" && jobId !== null && (
          <JobScreen jobId={jobId} onBack={() => setScreen("jobs")} onError={setError} />
        )}
        {screen === "alerts" && <AlertsScreen onError={setError} />}
      </main>
      <nav className="m-tabs">
        {(["overview", "jobs", "alerts"] as Screen[]).map((name) => (
          <button
            key={name}
            type="button"
            className={screen === name ? "m-tab m-tab-on" : "m-tab"}
            onClick={() => setScreen(name)}
          >
            {name === "overview" ? "Overview" : name === "jobs" ? "Jobs" : "Alerts"}
          </button>
        ))}
      </nav>
    </div>
  );
}

/* ---------------------------------------------------------------- overview */

function OverviewScreen({
  onOpenJob,
  onError,
}: {
  onOpenJob: (id: number) => void;
  onError: (message: string) => void;
}) {
  const [data, setData] = useState<Overview | null>(null);

  useEffect(() => {
    api<Overview>("/m/api/overview")
      .then(setData)
      .catch((failure: unknown) =>
        onError(failure instanceof Error ? failure.message : String(failure)),
      );
  }, [onError]);

  if (!data) return <p className="m-hint">Loading…</p>;

  return (
    <div className="m-stack">
      <section className="m-card">
        <div className="m-kpis">
          <div>
            <span className="m-kpi-value mono">{formatBytes(data.total_size_bytes)}</span>
            <span className="m-kpi-label">newest backups</span>
          </div>
          <div>
            <span className={data.failed_24h ? "m-kpi-value m-bad-text mono" : "m-kpi-value mono"}>
              {data.failed_24h}
            </span>
            <span className="m-kpi-label">failed in 24h</span>
          </div>
        </div>
        <p className="m-hint">Read-only. This page never changes a job.</p>
      </section>

      <section className="m-card">
        <h2 className="m-card-title">Jobs</h2>
        {data.jobs.length === 0 ? (
          <Empty>No jobs yet.</Empty>
        ) : (
          <ul className="m-list">
            {data.jobs.map((job) => (
              <li key={job.id}>
                <button type="button" className="m-row" onClick={() => onOpenJob(job.id)}>
                  <span className="m-row-main">
                    <strong>{job.name}</strong>
                    <span className="m-row-sub">
                      {job.server_name || "no server"} · {formatTime(job.last_run_at)}
                    </span>
                    <span className="m-row-sub">
                      {formatBytes(job.last_size_bytes)}
                      {job.failed_24h ? ` · ${job.failed_24h} failed in 24h` : ""}
                    </span>
                  </span>
                  <StatusPill status={job.last_status} />
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="m-card">
        <h2 className="m-card-title">Destinations</h2>
        {data.destinations.length === 0 ? (
          <Empty>No destinations yet.</Empty>
        ) : (
          <ul className="m-list">
            {data.destinations.map((destination) => (
              <li key={destination.id} className="m-row m-row-static">
                <span className="m-row-main">
                  <strong>{destination.name}</strong>
                  <span className="m-row-sub">
                    {destination.kind} · {destination.jobs} job(s)
                    {destination.enabled ? "" : " · disabled"}
                  </span>
                </span>
                <StatusPill status={destination.last_remote_status} />
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

/* -------------------------------------------------------------------- jobs */

function JobsScreen({
  onOpenJob,
  onError,
}: {
  onOpenJob: (id: number) => void;
  onError: (message: string) => void;
}) {
  const [jobs, setJobs] = useState<MobileJob[] | null>(null);

  useEffect(() => {
    api<MobileJob[]>("/m/api/jobs")
      .then(setJobs)
      .catch((failure: unknown) =>
        onError(failure instanceof Error ? failure.message : String(failure)),
      );
  }, [onError]);

  if (!jobs) return <p className="m-hint">Loading…</p>;

  return (
    <section className="m-card">
      <h2 className="m-card-title">All jobs</h2>
      {jobs.length === 0 ? (
        <Empty>No jobs yet.</Empty>
      ) : (
        <ul className="m-list">
          {jobs.map((job) => (
            <li key={job.id}>
              <button type="button" className="m-row" onClick={() => onOpenJob(job.id)}>
                <span className="m-row-main">
                  <strong>{job.name}</strong>
                  <span className="m-row-sub mono">{job.schedule_cron}</span>
                  <span className="m-row-sub">
                    {job.enabled ? "enabled" : "disabled"} · last {formatTime(job.last_run_at)}
                  </span>
                </span>
                <StatusPill status={job.last_status} />
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function JobScreen({
  jobId,
  onBack,
  onError,
}: {
  jobId: number;
  onBack: () => void;
  onError: (message: string) => void;
}) {
  const [detail, setDetail] = useState<JobDetail | null>(null);

  useEffect(() => {
    api<JobDetail>(`/m/api/jobs/${jobId}`)
      .then(setDetail)
      .catch((failure: unknown) =>
        onError(failure instanceof Error ? failure.message : String(failure)),
      );
  }, [jobId, onError]);

  if (!detail) return <p className="m-hint">Loading…</p>;

  return (
    <div className="m-stack">
      <button type="button" className="m-link" onClick={onBack}>
        ← Jobs
      </button>
      <section className="m-card">
        <h2 className="m-card-title">{detail.job.name}</h2>
        <p className="m-hint">
          {detail.job.server_name || "no server"} · {detail.job.schedule_cron} ·{" "}
          {detail.job.enabled ? "enabled" : "disabled"}
        </p>
        <div className="m-meta">
          <span>last {formatTime(detail.job.last_run_at)}</span>
          <StatusPill status={detail.job.last_status} />
        </div>
      </section>
      <section className="m-card">
        <h2 className="m-card-title">Recent runs</h2>
        {detail.runs.length === 0 ? (
          <Empty>No runs yet.</Empty>
        ) : (
          <ul className="m-list">
            {detail.runs.map((run) => (
              <li key={run.id} className="m-run">
                <div className="m-meta">
                  <span className="mono">{formatTime(run.started_at)}</span>
                  <StatusPill status={run.status} />
                </div>
                <div className="m-row-sub mono">
                  {formatDuration(run.duration_seconds)} · {formatBytes(run.size_bytes)}
                </div>
                {run.error && <p className="m-error-text">{run.error}</p>}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

/* ------------------------------------------------------------------ alerts */

function urlBase64ToUint8Array(value: string): Uint8Array {
  const padding = "=".repeat((4 - (value.length % 4)) % 4);
  const raw = atob((value + padding).replace(/-/g, "+").replace(/_/g, "/"));
  const bytes = new Uint8Array(raw.length);
  for (let index = 0; index < raw.length; index += 1) bytes[index] = raw.charCodeAt(index);
  return bytes;
}

const POLL_MS = 30_000;

function AlertsScreen({ onError }: { onError: (message: string) => void }) {
  const [alerts, setAlerts] = useState<AlertRow[] | null>(null);
  const [live, setLive] = useState<"connecting" | "live" | "polling">("connecting");
  const [notice, setNotice] = useState<string | null>(null);
  const [pushState, setPushState] = useState<"unknown" | "off" | "on" | "busy">("unknown");
  const mounted = useRef(true);

  const load = useCallback(async () => {
    try {
      const rows = await api<AlertRow[]>("/m/api/alerts");
      setAlerts(rows);
    } catch (failure) {
      onError(failure instanceof Error ? failure.message : String(failure));
    }
  }, [onError]);

  useEffect(() => {
    mounted.current = true;
    void load();
    return () => {
      mounted.current = false;
    };
  }, [load]);

  useEffect(() => {
    let source: EventSource | null = null;
    let timer: number | undefined;
    let failures = 0;
    let pollTimer: number | undefined;

    const startPolling = () => {
      if (pollTimer !== undefined) return;
      setLive("polling");
      pollTimer = window.setInterval(() => void load(), POLL_MS);
    };

    const connect = () => {
      source = new EventSource("/m/api/events");
      source.onopen = () => {
        failures = 0;
        setLive("live");
      };
      source.onmessage = (event) => {
        try {
          const row = JSON.parse(event.data) as AlertRow;
          setAlerts((current) => {
            const rows = current ?? [];
            if (rows.some((item) => item.id === row.id)) return rows;
            return [row, ...rows].slice(0, 100);
          });
        } catch {
          // Ignore one bad frame and keep the stream.
        }
      };
      source.onerror = () => {
        source?.close();
        failures += 1;
        if (failures >= 3) {
          startPolling();
          return;
        }
        setLive("connecting");
        timer = window.setTimeout(connect, Math.min(30_000, 2_000 * failures));
      };
    };

    connect();
    return () => {
      source?.close();
      if (timer !== undefined) window.clearTimeout(timer);
      if (pollTimer !== undefined) window.clearInterval(pollTimer);
    };
  }, [load]);

  const enablePush = async () => {
    setPushState("busy");
    setNotice(null);
    try {
      if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
        throw new Error("This browser does not support notifications.");
      }
      const permission = await Notification.requestPermission();
      if (permission !== "granted") throw new Error("Notification permission was not given.");
      const key = await api<{ configured: boolean; public_key: string }>("/m/api/push/key");
      if (!key.configured) throw new Error("Web Push is not configured on the server.");
      const registration = await navigator.serviceWorker.ready;
      const subscription = await registration.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: urlBase64ToUint8Array(key.public_key),
      });
      const json = subscription.toJSON();
      await api("/m/api/push/subscribe", {
        method: "POST",
        body: JSON.stringify({
          endpoint: subscription.endpoint,
          p256dh: json.keys?.p256dh ?? "",
          auth: json.keys?.auth ?? "",
          device: defaultDeviceName(),
        }),
      });
      setPushState("on");
      setNotice("Notifications are on for this phone.");
    } catch (failure) {
      setPushState("off");
      setNotice(failure instanceof Error ? failure.message : String(failure));
    }
  };

  const rows = alerts ?? [];

  return (
    <div className="m-stack">
      <section className="m-card">
        <div className="m-meta">
          <h2 className="m-card-title">Alerts</h2>
          <span className={live === "live" ? "m-pill m-ok" : "m-pill m-warn"}>
            {live === "live" ? "live" : live === "polling" ? "polling" : "connecting"}
          </span>
        </div>
        <p className="m-hint">
          {live === "polling"
            ? "The live stream is down. This list refreshes every 30 seconds."
            : "New alerts arrive as they happen."}
        </p>
        <button
          type="button"
          className="m-secondary"
          onClick={() => void enablePush()}
          disabled={pushState === "busy" || pushState === "on"}
        >
          {pushState === "on" ? "Notifications on" : "Enable notifications"}
        </button>
        {notice && <p className="m-hint">{notice}</p>}
      </section>

      <section className="m-card">
        {rows.length === 0 ? (
          <Empty>No alerts yet.</Empty>
        ) : (
          <ul className="m-list">
            {rows.map((row) => (
              <li key={row.id} className="m-run">
                <div className="m-meta">
                  <span className="m-row-sub mono">
                    {formatTime(row.time ?? row.occurred_at ?? "")}
                  </span>
                  {row.job && <span className="m-pill m-quiet">{row.job}</span>}
                </div>
                <p className="m-alert-text">{row.text}</p>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

export default MobileApp;
