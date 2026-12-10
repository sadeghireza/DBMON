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
import { LoginScreen } from "./auth";
import { JobsTab } from "./jobs";
import { RunsPanel } from "./runs";
import { AlertsTab, DestinationsTab, ServersTab } from "./settings";

type View = "settings" | "jobs" | "agents" | "runs";
type SettingsTab = "servers" | "destinations" | "alerts";

export default function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [session, setSession] = useState<Session | null | "loading">("loading");
  const [view, setView] = useState<View>("settings");
  const [tab, setTab] = useState<SettingsTab>("servers");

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

  if (session === "loading") {
    return (
      <main>
        <p className="empty">Checking session…</p>
      </main>
    );
  }

  if (session === null) {
    return (
      <LoginScreen
        onLoggedIn={(current) => {
          setSession(current);
          setView("settings");
        }}
      />
    );
  }

  return (
    <main>
      <header>
        <h1>DBMON</h1>
        <p className="subtitle">Database backup manager</p>
        <span className={health?.status === "ok" ? "badge ok" : "badge warn"}>
          {health ? `${health.status} · v${health.version}` : "offline"}
        </span>
        <span className="operator">
          {session.username}
          {session.totp_enabled ? " · 2FA" : ""}
        </span>
        <button className="ghost" onClick={() => void lock()}>
          Lock
        </button>
      </header>

      <nav className="views" aria-label="Sections">
        <button
          className={view === "settings" ? "view active" : "view"}
          onClick={() => setView("settings")}
        >
          Settings
        </button>
        <button className={view === "jobs" ? "view active" : "view"} onClick={() => setView("jobs")}>
          Jobs
        </button>
        <button
          className={view === "agents" ? "view active" : "view"}
          onClick={() => setView("agents")}
        >
          Agents
        </button>
        <button className={view === "runs" ? "view active" : "view"} onClick={() => setView("runs")}>
          Runs
        </button>
      </nav>

      {view === "jobs" ? (
        <JobsTab />
      ) : view === "agents" ? (
        <AgentsTab />
      ) : view === "settings" ? (
        <>
          <div className="tabs" role="tablist" aria-label="Settings">
            <button
              role="tab"
              aria-selected={tab === "servers"}
              className={tab === "servers" ? "tab active" : "tab"}
              onClick={() => setTab("servers")}
            >
              Servers
            </button>
            <button
              role="tab"
              aria-selected={tab === "destinations"}
              className={tab === "destinations" ? "tab active" : "tab"}
              onClick={() => setTab("destinations")}
            >
              Destinations
            </button>
            <button
              role="tab"
              aria-selected={tab === "alerts"}
              className={tab === "alerts" ? "tab active" : "tab"}
              onClick={() => setTab("alerts")}
            >
              Alerts
            </button>
          </div>
          {tab === "servers" && <ServersTab />}
          {tab === "destinations" && <DestinationsTab />}
          {tab === "alerts" && <AlertsTab />}
        </>
      ) : (
        <RunsPanel />
      )}
    </main>
  );
}
