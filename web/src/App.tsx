import { useEffect, useState } from "react";
import { fetchHealth, type Health } from "./api";
import { RunsPanel } from "./runs";
import { DestinationsTab, ServersTab } from "./settings";

type View = "settings" | "runs";
type SettingsTab = "servers" | "destinations";

export default function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [view, setView] = useState<View>("settings");
  const [tab, setTab] = useState<SettingsTab>("servers");

  useEffect(() => {
    fetchHealth()
      .then(setHealth)
      .catch(() => setHealth(null));
  }, []);

  return (
    <main>
      <header>
        <h1>DBMON</h1>
        <p className="subtitle">Database backup manager</p>
        <span className={health?.status === "ok" ? "badge ok" : "badge warn"}>
          {health ? `${health.status} · v${health.version}` : "offline"}
        </span>
      </header>

      <nav className="views" aria-label="Sections">
        <button
          className={view === "settings" ? "view active" : "view"}
          onClick={() => setView("settings")}
        >
          Settings
        </button>
        <button className={view === "runs" ? "view active" : "view"} onClick={() => setView("runs")}>
          Runs
        </button>
      </nav>

      {view === "settings" ? (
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
          </div>
          {tab === "servers" ? <ServersTab /> : <DestinationsTab />}
        </>
      ) : (
        <RunsPanel />
      )}
    </main>
  );
}
