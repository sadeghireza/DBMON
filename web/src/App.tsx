import { useEffect, useState } from "react";
import { fetchHealth, fetchRuns, fetchServers, type Health, type Run, type Server } from "./api";

export default function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [servers, setServers] = useState<Server[]>([]);
  const [runs, setRuns] = useState<Run[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    Promise.all([fetchHealth(), fetchServers(), fetchRuns()])
      .then(([healthData, serverData, runData]) => {
        setHealth(healthData);
        setServers(serverData);
        setRuns(runData);
      })
      .catch((reason: unknown) => setError(String(reason)));
  }, []);

  return (
    <main>
      <header>
        <h1>DBMON</h1>
        <p className="subtitle">Database backup manager</p>
        <span className={health?.status === "ok" ? "badge ok" : "badge warn"}>
          {health ? `${health.status} · v${health.version}` : "checking"}
        </span>
      </header>

      {error && <p className="error">API error: {error}</p>}

      <section>
        <h2>Servers</h2>
        {servers.length === 0 ? (
          <p className="empty">No servers registered.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Name</th>
                <th>Engine</th>
                <th>Version</th>
                <th>Host</th>
                <th>Database</th>
                <th>Scratch</th>
              </tr>
            </thead>
            <tbody>
              {servers.map((server) => (
                <tr key={server.id}>
                  <td>{server.name}</td>
                  <td>{server.engine}</td>
                  <td>{server.version}</td>
                  <td>
                    {server.host}:{server.port}
                  </td>
                  <td>{server.database}</td>
                  <td>{server.is_scratch ? "yes" : "no"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section>
        <h2>Recent runs</h2>
        {runs.length === 0 ? (
          <p className="empty">No backup runs yet.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>ID</th>
                <th>Job</th>
                <th>Status</th>
                <th>Started</th>
                <th>Size</th>
                <th>SHA-256</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((run) => (
                <tr key={run.id}>
                  <td>{run.id}</td>
                  <td>{run.job_id}</td>
                  <td>
                    <span className={`status ${run.status}`}>{run.status}</span>
                  </td>
                  <td>{new Date(run.started_at).toLocaleString()}</td>
                  <td>{run.size_bytes ? `${Math.round(run.size_bytes / 1024)} KiB` : "—"}</td>
                  <td className="mono">{run.sha256 ? `${run.sha256.slice(0, 12)}…` : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </main>
  );
}
