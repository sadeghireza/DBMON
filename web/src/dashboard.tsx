import { useEffect, useState } from "react";
import {
  fetchAgents,
  fetchDashboard,
  type Agent,
  type Dashboard,
  type DashboardDayRuns,
  type DashboardDaySize,
  type DashboardJob,
  type DashboardServer,
} from "./api";
import { AuditHistory } from "./audit";
import { formatBytes, formatDate, formatDuration, formatTime } from "./format";
import { EmptyState, StatusChip } from "./ui";

type PanelView = "jobs" | "servers" | "agents" | "runs";

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function serverStatus(server: DashboardServer): string {
  if (!server.enabled) {
    return "disabled";
  }
  if (server.jobs.some((job) => job.last_status === "failed" || job.last_status === "timed_out")) {
    return "failed";
  }
  if (server.jobs.some((job) => !job.last_status)) {
    return "pending";
  }
  return "succeeded";
}

function RunsChart({ series }: { series: DashboardDayRuns[] }) {
  const width = 620;
  const height = 210;
  const left = 30;
  const right = 8;
  const top = 10;
  const bottom = 26;
  const plotW = width - left - right;
  const plotH = height - top - bottom;
  const max = Math.max(1, ...series.map((day) => day.succeeded + day.failed));
  const yMax = max <= 4 ? max : Math.ceil(max / 4) * 4;
  const ticks = max <= 4 ? max : 4;
  const slot = plotW / series.length;
  const barW = Math.max(6, slot * 0.56);

  return (
    <svg className="chart" viewBox={`0 0 ${width} ${height}`} role="img" aria-label="Runs per day">
      {Array.from({ length: ticks + 1 }, (_, index) => {
        const value = (yMax / ticks) * index;
        const y = top + plotH - (index / ticks) * plotH;
        return (
          <g key={index}>
            <line x1={left} y1={y} x2={width - right} y2={y} stroke="var(--grid)" />
            <text x={left - 6} y={y + 3} textAnchor="end" className="chart-axis">
              {value}
            </text>
          </g>
        );
      })}
      {series.map((day, index) => {
        const x = left + index * slot + (slot - barW) / 2;
        const okH = (day.succeeded / yMax) * plotH;
        const badH = (day.failed / yMax) * plotH;
        const total = day.succeeded + day.failed;
        return (
          <g key={day.date}>
            <rect
              x={x}
              y={top + plotH - okH}
              width={barW}
              height={okH}
              fill="var(--ok)"
              rx="1.5"
            >
              <title>{`${day.date}: ${day.succeeded} succeeded, ${day.failed} failed`}</title>
            </rect>
            <rect
              x={x}
              y={top + plotH - okH - badH}
              width={barW}
              height={badH}
              fill="var(--down)"
              rx="1.5"
            >
              <title>{`${day.date}: ${day.succeeded} succeeded, ${day.failed} failed`}</title>
            </rect>
            {total === 0 && (
              <rect x={x} y={top + plotH - 1} width={barW} height={1} fill="var(--line-strong)" />
            )}
            {(index % 4 === 0 || index === series.length - 1) && (
              <text
                x={x + barW / 2}
                y={height - 8}
                textAnchor="middle"
                className="chart-axis"
              >
                {formatDate(day.date)}
              </text>
            )}
          </g>
        );
      })}
    </svg>
  );
}

function storageUnit(maxBytes: number): { label: string; divisor: number; digits: number } {
  if (maxBytes >= 1024 ** 4) {
    return { label: "TB", divisor: 1024 ** 4, digits: 2 };
  }
  if (maxBytes >= 1024 ** 3) {
    return { label: "GB", divisor: 1024 ** 3, digits: 2 };
  }
  if (maxBytes >= 1024 ** 2) {
    return { label: "MB", divisor: 1024 ** 2, digits: 1 };
  }
  if (maxBytes >= 1024) {
    return { label: "KB", divisor: 1024, digits: 1 };
  }
  return { label: "B", divisor: 1, digits: 0 };
}

function StorageChart({ series }: { series: DashboardDaySize[] }) {
  const width = 620;
  const height = 210;
  const left = 46;
  const right = 8;
  const top = 10;
  const bottom = 26;
  const plotW = width - left - right;
  const plotH = height - top - bottom;
  const max = Math.max(1, ...series.map((day) => day.size_bytes));
  const unit = storageUnit(max);
  const step = series.length > 1 ? plotW / (series.length - 1) : plotW;
  const points = series.map((day, index) => {
    const x = left + index * step;
    const y = top + plotH - (day.size_bytes / max) * plotH;
    return { x, y, day };
  });
  const line = points.map((point) => `${point.x.toFixed(1)},${point.y.toFixed(1)}`).join(" ");
  const area = points.length
    ? `M ${points[0].x} ${top + plotH} L ${line.replaceAll(" ", " L ")} L ${
        points[points.length - 1].x
      } ${top + plotH} Z`
    : "";
  const ticks = 4;

  return (
    <svg
      className="chart"
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label="Backup size per day in gigabytes"
    >
      {Array.from({ length: ticks + 1 }, (_, index) => {
        const value = (max / ticks) * index;
        const y = top + plotH - (index / ticks) * plotH;
        return (
          <g key={index}>
            <line x1={left} y1={y} x2={width - right} y2={y} stroke="var(--grid)" />
            <text x={left - 6} y={y + 3} textAnchor="end" className="chart-axis">
              {(value / unit.divisor).toFixed(unit.digits)}
            </text>
          </g>
        );
      })}
      {area && <path d={area} fill="var(--info)" opacity="0.12" />}
      {line && <polyline points={line} fill="none" stroke="var(--info)" strokeWidth="1.6" />}
      {points.map((point, index) => (
        <g key={point.day.date}>
          <circle cx={point.x} cy={point.y} r="8" fill="transparent">
            <title>{`${point.day.date}: ${formatBytes(point.day.size_bytes)}`}</title>
          </circle>
          {(index === 0 || index === points.length - 1 || index % 10 === 0) && (
            <text
              x={point.x}
              y={height - 8}
              textAnchor={index === 0 ? "start" : index === points.length - 1 ? "end" : "middle"}
              className="chart-axis"
            >
              {formatDate(point.day.date)}
            </text>
          )}
        </g>
      ))}
    </svg>
  );
}

function JobRow({ job }: { job: DashboardJob }) {
  return (
    <tr>
      <td>
        <span className="row-title">
          <strong>{job.name}</strong>
          {!job.enabled && <StatusChip status="disabled" label="disabled" />}
        </span>
        <span className="row-sub mono">{job.schedule_cron}</span>
      </td>
      <td>
        {job.last_status ? (
          <StatusChip status={job.last_status} />
        ) : (
          <StatusChip status="pending" label="never run" />
        )}
      </td>
      <td className="mono">{formatTime(job.last_run_at)}</td>
      <td className="mono">{formatBytes(job.last_size_bytes)}</td>
      <td className="mono">{formatDuration(job.last_duration_seconds)}</td>
      <td className="mono">{job.next_run_at ? formatTime(job.next_run_at) : "—"}</td>
      <td>{job.agent_name ? <span className="tag">agent · {job.agent_name}</span> : "server"}</td>
    </tr>
  );
}

function ServerCard({
  server,
  onOpen,
}: {
  server: DashboardServer;
  onOpen: (id: number) => void;
}) {
  const runs = server.jobs
    .filter((job) => job.last_run_at)
    .sort((a, b) => String(b.last_run_at).localeCompare(String(a.last_run_at)));
  const last = runs[0];
  const next = server.jobs
    .map((job) => job.next_run_at)
    .filter((value): value is string => Boolean(value))
    .sort()[0];
  return (
    <button className="server-card" onClick={() => onOpen(server.id)}>
      <span className="server-card__head">
        <span className="row-title">
          <strong>{server.name}</strong>
          <StatusChip status={serverStatus(server)} />
        </span>
        <span className="tag mono">
          {server.engine} {server.version}
        </span>
      </span>
      <span className="row-sub mono">
        {server.host}:{server.port}/{server.database}
      </span>
      <span className="server-card__grid">
        <span>
          <span className="kpi-label">Last backup</span>
          <span className="mono">{last ? formatTime(last.last_run_at) : "never"}</span>
        </span>
        <span>
          <span className="kpi-label">Size</span>
          <span className="mono">{last ? formatBytes(last.last_size_bytes) : "—"}</span>
        </span>
        <span>
          <span className="kpi-label">Next run</span>
          <span className="mono">{next ? formatTime(next) : "—"}</span>
        </span>
        <span>
          <span className="kpi-label">Jobs</span>
          <span className="mono">{server.jobs.length}</span>
        </span>
      </span>
    </button>
  );
}

function AgentStrip({ agents }: { agents: Agent[] }) {
  if (agents.length === 0) {
    return <p className="empty">No agents. Create one to reach a database behind a firewall.</p>;
  }
  return (
    <div className="agent-strip">
      {agents.map((agent) => (
        <div className="agent-cell" key={agent.id}>
          <span className="row-title">
            <strong>{agent.name}</strong>
            <StatusChip
              status={agent.revoked ? "revoked" : agent.paired ? "paired" : "waiting"}
              label={agent.revoked ? "revoked" : agent.paired ? "paired" : "waiting"}
            />
          </span>
          <p className="row-sub mono">
            seen {agent.last_seen_at ? formatTime(agent.last_seen_at) : "never"}
            {agent.version ? ` · v${agent.version}` : ""}
          </p>
          <p className="row-sub">
            {agent.jobs.length ? `${agent.jobs.length} job${agent.jobs.length === 1 ? "" : "s"}` : "no jobs"}
          </p>
        </div>
      ))}
    </div>
  );
}

export function ServerView({
  serverId,
  onBack,
}: {
  serverId: number;
  onBack: () => void;
}) {
  const [data, setData] = useState<Dashboard | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    fetchDashboard()
      .then(setData)
      .catch((reason: unknown) => setError(messageOf(reason)));
  }, []);
  if (error) {
    return <p className="error">{error}</p>;
  }
  const server = data?.servers.find((row) => row.id === serverId);
  if (!server) {
    return <p className="empty">Reading server…</p>;
  }
  const runs = server.jobs
    .filter((job) => job.last_run_at)
    .sort((a, b) => String(b.last_run_at).localeCompare(String(a.last_run_at)));
  return (
    <div className="stack">
      <section className="panel">
        <div className="panel-head">
          <div>
            <h3>{server.name}</h3>
            <p className="panel-hint mono">
              {server.engine} {server.version} · {server.host}:{server.port}/{server.database}
            </p>
          </div>
          <button className="ghost" onClick={onBack}>
            Back to dashboard
          </button>
        </div>
        <div className="server-card__grid wide">
          <span>
            <span className="kpi-label">Status</span>
            <StatusChip status={serverStatus(server)} />
          </span>
          <span>
            <span className="kpi-label">Last backup</span>
            <span className="mono">{runs[0] ? formatTime(runs[0].last_run_at) : "never"}</span>
          </span>
          <span>
            <span className="kpi-label">Backup size</span>
            <span className="mono">{runs[0] ? formatBytes(runs[0].last_size_bytes) : "—"}</span>
          </span>
          <span>
            <span className="kpi-label">Jobs</span>
            <span className="mono">{server.jobs.length}</span>
          </span>
        </div>
      </section>
      <section className="panel">
        <div className="panel-head">
          <h3>History</h3>
        </div>
        <AuditHistory entityType="server" entityId={serverId} />
      </section>
      <section className="panel">
        <div className="panel-head">
          <h3>Jobs on this server</h3>
        </div>
        {server.jobs.length === 0 ? (
          <p className="empty">No job writes this server yet.</p>
        ) : (
          <div className="table-wrap">
            <table className="board-table">
              <thead>
                <tr>
                  <th>Job</th>
                  <th>Status</th>
                  <th>Last run</th>
                  <th>Size</th>
                  <th>Duration</th>
                  <th>Next run</th>
                  <th>Runner</th>
                </tr>
              </thead>
              <tbody>
                {server.jobs.map((job) => (
                  <JobRow key={job.id} job={job} />
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}

export function DashboardView({
  onNavigate,
  onOpenRun,
  onOpenServer,
}: {
  onNavigate: (view: PanelView) => void;
  onOpenRun: (runId: number) => void;
  onOpenServer: (serverId: number) => void;
}) {
  const [data, setData] = useState<Dashboard | null>(null);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    Promise.all([fetchDashboard(), fetchAgents()])
      .then(([dashboard, agentRows]) => {
        setData(dashboard);
        setAgents(agentRows);
      })
      .catch((reason: unknown) => setError(messageOf(reason)));
  }, []);

  if (error) {
    return (
      <section className="panel">
        <EmptyState
          action={
            <button className="primary" onClick={() => window.location.reload()}>
              Try again
            </button>
          }
        >
          The dashboard could not load: {error}
        </EmptyState>
      </section>
    );
  }

  if (!data) {
    return (
      <section className="panel">
        <p className="empty">Reading run history…</p>
      </section>
    );
  }

  const { kpis } = data;
  const noServers = data.servers.length === 0;

  return (
    <div className="stack dash">
      <section className="kpis" aria-label="Today at a glance">
        <div className="kpi">
          <span className="kpi-label">Runs today</span>
          <strong className="kpi-value mono">{kpis.runs_today}</strong>
          <span className="kpi-caption">since 00:00 UTC</span>
        </div>
        <div className="kpi">
          <span className="kpi-label">Success rate · 7d</span>
          <strong className="kpi-value mono">
            {kpis.success_rate_7d === null ? "—" : `${kpis.success_rate_7d.toFixed(1)}%`}
          </strong>
          <span className="kpi-caption">of finished runs</span>
        </div>
        <div className="kpi">
          <span className="kpi-label">Backup size</span>
          <strong className="kpi-value mono">{formatBytes(kpis.total_size_bytes)}</strong>
          <span className="kpi-caption">latest verified copy per job</span>
        </div>
        <div className="kpi">
          <span className="kpi-label">Archived size</span>
          <strong className="kpi-value mono">{formatBytes(kpis.archived_size_bytes)}</strong>
          <span className="kpi-caption">all stored run output</span>
        </div>
        <div className="kpi">
          <span className="kpi-label">Legal hold</span>
          <strong className="kpi-value mono">{formatBytes(kpis.held_size_bytes)}</strong>
          <span className="kpi-caption">pinned, never deleted</span>
        </div>
        <div className="kpi">
          <span className="kpi-label">Last failure</span>
          <strong className={`kpi-value kpi-time mono ${kpis.last_failure_at ? "is-down" : ""}`}>
            {kpis.last_failure_at ? formatTime(kpis.last_failure_at) : "none"}
          </strong>
          <span className="kpi-caption">
            {kpis.last_failure_job || "no failed run on record"}
          </span>
        </div>
      </section>

      <div className="charts">
        <section className="panel chart-panel">
          <div className="panel-head">
            <div>
              <h3>Runs per day</h3>
              <p className="panel-hint">Last 14 days · success and failure</p>
            </div>
            <div className="legend">
              <span className="legend-item ok">succeeded</span>
              <span className="legend-item down">failed</span>
            </div>
          </div>
          <RunsChart series={data.runs_series} />
        </section>
        <section className="panel chart-panel">
          <div className="panel-head">
            <div>
              <h3>Storage growth</h3>
              <p className="panel-hint">Last 30 days · newest copy per job</p>
            </div>
            <span className="axis-unit mono">{storageUnit(Math.max(1, ...data.size_series.map((day) => day.size_bytes))).label}</span>
          </div>
          <StorageChart series={data.size_series} />
        </section>
      </div>

      <section className="panel">
        <div className="panel-head">
          <div>
            <h3>Server board</h3>
            <p className="panel-hint">Choose a server to see its jobs and recent runs.</p>
          </div>
          <button className="ghost" onClick={() => onNavigate("servers")}>
            Manage servers
          </button>
        </div>
        {noServers ? (
          <EmptyState
            action={
              <button className="primary" onClick={() => onNavigate("servers")}>
                Add a server
              </button>
            }
          >
            No source server is registered. Add one to schedule the first backup.
          </EmptyState>
        ) : (
          <div className="server-cards">
            {data.servers.map((server) => (
              <ServerCard key={server.id} server={server} onOpen={onOpenServer} />
            ))}
          </div>
        )}
      </section>

      <div className="dash-split">
        <section className="panel">
          <div className="panel-head">
            <h3>Recent runs</h3>
            <button className="ghost" onClick={() => onNavigate("runs")}>
              All runs
            </button>
          </div>
          {data.recent_runs.length === 0 ? (
            <EmptyState
              action={
                <button className="primary" onClick={() => onNavigate("jobs")}>
                  Open jobs
                </button>
              }
            >
              No run has started yet. Run a job now or wait for its cron time.
            </EmptyState>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Job</th>
                    <th>Status</th>
                    <th>Size</th>
                    <th>Duration</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {data.recent_runs.map((run) => (
                    <tr
                      key={run.id}
                      className="clickable"
                      onClick={() => onOpenRun(run.id)}
                    >
                      <td className="mono">{formatTime(run.started_at)}</td>
                      <td>{run.job_name || `job ${run.id}`}</td>
                      <td>
                        <StatusChip status={run.status} />
                      </td>
                      <td className="mono">{formatBytes(run.size_bytes)}</td>
                      <td className="mono">{formatDuration(run.duration_seconds)}</td>
                      <td>
                        <button
                          className="link"
                          onClick={(event) => {
                            event.stopPropagation();
                            onOpenRun(run.id);
                          }}
                        >
                          Open
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="panel">
          <div className="panel-head">
            <h3>Agents</h3>
            <button className="ghost" onClick={() => onNavigate("agents")}>
              Manage
            </button>
          </div>
          <AgentStrip agents={agents} />
        </section>
      </div>
    </div>
  );
}
