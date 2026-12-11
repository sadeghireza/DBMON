import { useEffect, useState } from "react";
import {
  ApiError,
  createAgent,
  fetchAgents,
  revokeAgent,
  setAgentPin,
  type Agent,
  type AgentCreated,
} from "./api";
import { useRole } from "./roles";
import { StatusChip } from "./ui";

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function fieldErrorsOf(error: unknown): Record<string, string> {
  return error instanceof ApiError ? error.fieldErrors : { form: messageOf(error) };
}

function certificateText(agent: Agent): string {
  if (agent.certificate_ok === true) return "Server certificate matches the pin.";
  if (agent.certificate_ok === false) return "The server certificate does NOT match the pin.";
  return "No certificate pin yet.";
}

export function AgentsTab() {
  const { can } = useRole();
  const [agents, setAgents] = useState<Agent[]>([]);
  const [name, setName] = useState("");
  const [created, setCreated] = useState<AgentCreated | null>(null);
  const [pins, setPins] = useState<Record<number, string>>({});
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

  const savePin = async (agent: Agent) => {
    setError(null);
    setNotice(null);
    try {
      await setAgentPin(agent.id, (pins[agent.id] ?? agent.pin_sha256).trim());
      setNotice(`Pin saved for ${agent.name}.`);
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
          An agent runs inside the client network and polls DBMON over outbound HTTPS. It needs no
          inbound port. Enrol it once with a token, then assign jobs to it.
        </p>
        {error && <p className="error">{error}</p>}
        {notice && <p className="notice">{notice}</p>}
        {agents.length === 0 ? (
          <p className="empty">
            No agents yet. Create the first agent below, then enrol it inside the client network.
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
                        agent.revoked ? "revoked" : agent.paired ? "connected" : "waiting for enrol"
                      }
                    />
                    {agent.version && <span className="tag mono">v{agent.version}</span>}
                    {agent.host_name && <span className="tag mono">{agent.host_name}</span>}
                  </div>
                  <p className="row-meta">
                    Last seen:{" "}
                    {agent.last_seen_at
                      ? new Date(agent.last_seen_at).toLocaleString("en-GB")
                      : "never"}
                  </p>
                  <p className={agent.certificate_ok === false ? "row-meta error" : "row-meta"}>
                    {certificateText(agent)}
                    {agent.tls_fingerprint && (
                      <span className="mono"> Seen: {agent.tls_fingerprint.slice(0, 16)}…</span>
                    )}
                  </p>
                  <p className="row-meta">
                    Jobs: {agent.jobs.length ? agent.jobs.join(", ") : "none"}
                  </p>
                  {!agent.revoked && can("manage_agents") && (
                    <div className="row-actions">
                      <input
                        className="mono"
                        placeholder="Certificate SHA-256 pin (optional)"
                        value={pins[agent.id] ?? agent.pin_sha256}
                        onChange={(event) =>
                          setPins({ ...pins, [agent.id]: event.target.value })
                        }
                      />
                      <button className="ghost" onClick={() => void savePin(agent)}>
                        Save pin
                      </button>
                    </div>
                  )}
                </div>
                <div className="row-actions">
                  {can("manage_agents") && (
                    <button
                      className="ghost danger"
                      disabled={agent.revoked}
                      onClick={() => void revoke(agent)}
                    >
                      Revoke
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>

      {can("manage_agents") && (
      <section className="panel">
        <div className="panel-head">
          <h3>Enrol an agent</h3>
        </div>
        <p className="panel-hint">
          The enrolment token is shown one time and expires after one hour. The agent exchanges it
          for its own long-lived secret and stores it in a 0600 file.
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
                <span className="label">Site name</span>
                <input
                  value={name}
                  placeholder="site-a"
                  onChange={(event) => setName(event.target.value)}
                />
                {errors.name && <span className="field-error">{errors.name}</span>}
                <span className="hint">A short name for the client site or database server.</span>
              </label>
            </div>
          </div>
          <div className="editor-actions">
            <button type="submit" className="primary" disabled={busy || !name.trim()}>
              {busy ? "Creating…" : "Create enrol token"}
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
              Run the installer with this token as its only input. It enrols the agent and stores
              the secret in a 0600 file.
            </p>
          </div>
        )}
      </section>
      )}
    </div>
  );
}
