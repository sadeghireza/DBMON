import { useEffect, useState } from "react";
import {
  UNAUTHORIZED_EVENT,
  fetchHealth,
  fetchSession,
  logout,
  setCsrfToken,
  type Health,
  type Session,
} from "./api";
import { AgentsTab } from "./agents";
import { ArtifactsView } from "./artifacts";
import { AuditView } from "./audit";
import { LoginScreen } from "./auth";
import { DashboardView, ServerView } from "./dashboard";
import { JobsTab } from "./jobs";
import { OracleSupportView } from "./oracle";
import { RunsPanel } from "./runs";
import { can, roleLabel, RoleContext, type Ability } from "./roles";
import { AlertsTab, DestinationsTab, ServersTab } from "./settings";
import { Icon, type IconName } from "./ui";
import { UsersTab } from "./users";

type View =
  | "dashboard"
  | "runs"
  | "artifacts"
  | "server"
  | "jobs"
  | "servers"
  | "storage"
  | "oracle"
  | "agents"
  | "audit"
  | "settings"
  | "users";

const NAV: {
  label: string;
  items: { view: View; label: string; icon: IconName; ability?: Ability }[];
}[] = [
  {
    label: "Monitor",
    items: [
      { view: "dashboard", label: "Dashboard", icon: "dashboard", ability: "read" },
      { view: "runs", label: "Runs", icon: "runs", ability: "read" },
      { view: "artifacts", label: "Artifacts", icon: "storage", ability: "read" },
    ],
  },
  {
    label: "Manage",
    items: [
      { view: "jobs", label: "Jobs", icon: "jobs", ability: "read" },
      { view: "servers", label: "Servers", icon: "servers", ability: "read" },
      { view: "storage", label: "Storage", icon: "storage", ability: "read" },
      { view: "oracle", label: "Database support", icon: "servers", ability: "read" },
      { view: "agents", label: "Agents", icon: "agents", ability: "read" },
    ],
  },
  {
    label: "System",
    items: [
      { view: "audit", label: "Audit log", icon: "runs", ability: "read" },
      { view: "users", label: "Users", icon: "agents", ability: "users" },
      { view: "settings", label: "Settings", icon: "settings", ability: "settings" },
    ],
  },
];

const TITLES: Record<View, { title: string; subtitle: string }> = {
  dashboard: { title: "Dashboard", subtitle: "Backup health across every server" },
  runs: { title: "Runs", subtitle: "History, copies and restore tests" },
  artifacts: { title: "Artifacts", subtitle: "Stored files, chain, state and legal hold" },
  server: { title: "Server", subtitle: "Jobs and last result on one server" },
  jobs: { title: "Jobs", subtitle: "Schedules, retention and storage" },
  servers: { title: "Servers", subtitle: "Source databases" },
  storage: { title: "Storage", subtitle: "Destinations and remote copies" },
  oracle: { title: "Database support", subtitle: "Version families, privileges and limits" },
  agents: { title: "Agents", subtitle: "Outbound backup runners" },
  audit: { title: "Audit log", subtitle: "Who changed what, field by field" },
  users: { title: "Users", subtitle: "Accounts, roles and access" },
  settings: { title: "Settings", subtitle: "Alert channels" },
};

export default function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [session, setSession] = useState<Session | null | "loading">("loading");
  const [view, setView] = useState<View>("dashboard");
  const [runId, setRunId] = useState<number | null>(null);
  const [serverId, setServerId] = useState<number | null>(null);

  useEffect(() => {
    fetchHealth()
      .then(setHealth)
      .catch(() => setHealth(null));
  }, []);

  useEffect(() => {
    fetchSession()
      .then((current) => {
        setCsrfToken(current.csrf_token);
        setSession(current);
      })
      .catch(() => {
        setCsrfToken(null);
        setSession(null);
      });
  }, []);

  useEffect(() => {
    const handler = () => {
      setCsrfToken(null);
      setSession(null);
    };
    window.addEventListener(UNAUTHORIZED_EVENT, handler);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, handler);
  }, []);

  const lock = async () => {
    try {
      await logout();
    } catch {
      // The session may already be gone. The screen moves to login either way.
    }
    setCsrfToken(null);
    setSession(null);
  };

  const openRun = (id: number) => {
    setRunId(id);
    setView("runs");
  };

  if (session === "loading") {
    return (
      <main className="boot">
        <span className="rail__mark">DB</span>
        <p className="empty">Checking session…</p>
      </main>
    );
  }

  if (session === null) {
    return (
      <LoginScreen
        onLoggedIn={(current) => {
          setSession(current);
          setView("dashboard");
        }}
      />
    );
  }

  const title = TITLES[view];
  const groups = NAV.map((group) => ({
    ...group,
    items: group.items.filter((item) => !item.ability || can(session.role, item.ability)),
  })).filter((group) => group.items.length > 0);
  const role = roleLabel(session.role);

  return (
    <RoleContext.Provider value={{ role: session.role }}>
    <div className="app">
      <aside className="rail">
        <div className="rail__brand">
          <span className="rail__mark">DB</span>
          <span className="rail__name">DBMON</span>
        </div>
        <nav className="rail__nav" aria-label="Sections">
          {groups.map((group) => (
            <div className="rail__group" key={group.label}>
              <span className="rail__label">{group.label}</span>
              {group.items.map((item) => (
                <button
                  key={item.view}
                  className={view === item.view ? "nav-item active" : "nav-item"}
                  onClick={() => setView(item.view)}
                  title={item.label}
                  aria-current={view === item.view ? "page" : undefined}
                >
                  <Icon name={item.icon} />
                  <span className="nav-label">{item.label}</span>
                </button>
              ))}
            </div>
          ))}
        </nav>
        <div className="rail__foot">
          <span className="rail__health">
            <span className={`dot ${health?.status === "ok" ? "ok" : "down"}`} />
            <span className="nav-label">
              {health ? `API ${health.status} · v${health.version}` : "API offline"}
            </span>
          </span>
          <span className="rail__operator nav-label">
            {session.username} · {role}
            {session.totp_enabled ? " · 2FA" : ""}
          </span>
          <button className="nav-item" onClick={() => void lock()} title="Lock session">
            <Icon name="lock" />
            <span className="nav-label">Lock</span>
          </button>
        </div>
      </aside>

      <main className="main">
        <header className="topbar">
          <div>
            <h1>{title.title}</h1>
            <p className="subtitle">{title.subtitle}</p>
          </div>
          <div className="topbar__meta">
            <span className="chip quiet mono">v{health?.version ?? "—"}</span>
            <span className="operator mono">
              {session.username} · {role}
            </span>
          </div>
        </header>
        <div className="content">
          {view === "dashboard" && (
            <DashboardView
              onNavigate={setView}
              onOpenRun={openRun}
              onOpenServer={(id) => {
                setServerId(id);
                setView("server");
              }}
            />
          )}
          {view === "artifacts" && <ArtifactsView />}
          {view === "server" && serverId !== null && (
            <ServerView serverId={serverId} onBack={() => setView("dashboard")} />
          )}
          {view === "runs" && (
            <RunsPanel initialRunId={runId} onRunOpened={() => setRunId(null)} />
          )}
          {view === "jobs" && <JobsTab />}
          {view === "servers" && <ServersTab />}
          {view === "storage" && <DestinationsTab />}
          {view === "oracle" && <OracleSupportView />}
          {view === "agents" && <AgentsTab />}
          {view === "audit" && <AuditView />}
          {view === "users" && <UsersTab />}
          {view === "settings" && <AlertsTab />}
        </div>
      </main>
    </div>
    </RoleContext.Provider>
  );
}
