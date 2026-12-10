import { useEffect, useState } from "react";
import {
  ApiError,
  createAgent,
  fetchAgents,
  revokeAgent,
  type Agent,
  type AgentCreated,
} from "./api";
import { StatusChip } from "./ui";

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function fieldErrorsOf(error: unknown): Record<string, string> {
  return error instanceof ApiError ? error.fieldErrors : { form: messageOf(error) };
}

export function AgentsTab() {
  const [agents, setAgents] = useState<Agent[]>([]);
  const [name, setName] = useState("");
  const [created, setCreated] = useState<AgentCreated | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = () => {
    fetchAgents()
      .then(setAgents)
      .catch((reason: unknown) => setError(messageOf(reason)));
  };

  useEffect(load, []);

  const create = async () => {
    setBusy(true);
    setErrors({});
    setError(null);
    setNotice(null);
    try {
      const agent = await createAgent(name.trim());
      setCreated(agent);
      setName("");
      load();
    } catch (failure) {
      setErrors(fieldErrorsOf(failure));
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (agent: Agent) => {
    if (!window.confirm(`Revoke agent ${agent.name}? Its next poll will be refused.`)) {
      return;
    }
    setError(null);
    setNotice(null);
    try {
      await revokeAgent(agent.id);
      setNotice(`${agent.name} revoked.`);
      load();
    } catch (failure) {
      setError(messageOf(failure));
    }
  };

  return (
    <div className="stack">
      <section className="panel">
        <div className="panel-head">
          <h3>Agents</h3>
          <span className="pill quiet">outbound HTTPS only</span>
        </div>
        <p className="panel-hint">
          An agent runs on the database server and polls DBMON. It needs no inbound port. Pair it
          once with a token, then assign jobs to it.
        </p>
        {error && <p className="error">{error}</p>}
        {notice && <p className="notice">{notice}</p>}
        {agents.length === 0 ? (
          <p className="empty">
            No agents yet. Create the first agent below, then pair it on the database server.
          </p>
        ) : (
          <ul className="rows">
            {agents.map((agent) => (
              <li key={agent.id} className="row">
                <div className="row-main">
                  <div className="row-title">
                    <strong>{agent.name}</strong>
                    <StatusChip
                      status={agent.revoked ? "revoked" : agent.paired ? "paired" : "waiting"}
                      label={
                        agent.revoked ? "revoked" : agent.paired ? "paired" : "waiting for pair"
                      }
                    />
                    {agent.version && <span className="tag mono">v{agent.version}</span>}
                  </div>
                  <p className="row-meta">
                    Last seen:{" "}
                    {agent.last_seen_at
                      ? new Date(agent.last_seen_at).toLocaleString()
                      : "never"}
                  </p>
                  <p className="row-meta">
                    Jobs: {agent.jobs.length ? agent.jobs.join(", ") : "none"}
                  </p>
                </div>
                <div className="row-actions">
                  <button
                    className="ghost danger"
                    disabled={agent.revoked}
                    onClick={() => void revoke(agent)}
                  >
                    Revoke
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="panel">
        <div className="panel-head">
          <h3>Create an agent</h3>
        </div>
        <p className="panel-hint">
          The pairing token is shown one time and expires after one hour. The agent exchanges it
          for its own credential.
        </p>
        {errors.form && <p className="error">{errors.form}</p>}
        <form
          className="editor"
          onSubmit={(event) => {
            event.preventDefault();
            void create();
          }}
        >
          <div className="grid">
            <div className="field wide">
              <label>
                <span className="label">Name</span>
                <input
                  value={name}
                  placeholder="site-a"
                  onChange={(event) => setName(event.target.value)}
                />
                {errors.name && <span className="field-error">{errors.name}</span>}
                <span className="hint">A short name for the database server.</span>
              </label>
            </div>
          </div>
          <div className="editor-actions">
            <button type="submit" className="primary" disabled={busy || !name.trim()}>
              {busy ? "Creating…" : "Create agent"}
            </button>
          </div>
        </form>
        {created && (
          <div className="token-box">
            <p className="notice">
              Token for {created.name}. Copy it now. It is not shown again.
            </p>
            <textarea className="mono" readOnly rows={3} value={created.token} />
            <button
              type="button"
              className="ghost"
              onClick={() => {
                void navigator.clipboard.writeText(created.token);
              }}
            >
              Copy token
            </button>
            <p className="hint">
              Run this on the database server:{" "}
              <span className="mono">
                dbmon agent run --server-url https://your-dbmon --token-file /tmp/agent.token
              </span>
            </p>
          </div>
        )}
      </section>
    </div>
  );
}
