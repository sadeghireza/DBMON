import { useEffect, useState } from "react";
import {
  createUser,
  deleteUser,
  disableUserTotp,
  fetchUsers,
  resetUserPassword,
  updateUser,
  type UserAccount,
} from "./api";
import { roleLabel } from "./roles";

const ROLES = ["viewer", "operator", "admin", "superadmin"];

function messageOf(reason: unknown): string {
  return reason instanceof Error ? reason.message : String(reason);
}

export function UsersTab() {
  const [users, setUsers] = useState<UserAccount[]>([]);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState("viewer");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = () => {
    fetchUsers()
      .then(setUsers)
      .catch((reason: unknown) => setError(messageOf(reason)));
  };

  useEffect(load, []);

  const add = async () => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await createUser({ username: username.trim(), password, role, active: true });
      setUsername("");
      setPassword("");
      setRole("viewer");
      setNotice("User added.");
      load();
    } catch (reason) {
      setError(messageOf(reason));
    } finally {
      setBusy(false);
    }
  };

  const changeRole = async (row: UserAccount, next: string) => {
    setError(null);
    setNotice(null);
    try {
      await updateUser(row.id, { role: next });
      setNotice(`${row.username} is now ${roleLabel(next)}.`);
      load();
    } catch (reason) {
      setError(messageOf(reason));
    }
  };

  const toggleActive = async (row: UserAccount) => {
    setError(null);
    setNotice(null);
    try {
      await updateUser(row.id, { active: !row.active });
      setNotice(`${row.username} is now ${row.active ? "disabled" : "active"}.`);
      load();
    } catch (reason) {
      setError(messageOf(reason));
    }
  };

  const resetPassword = async (row: UserAccount) => {
    const next = window.prompt(`New password for ${row.username}`);
    if (!next) return;
    setError(null);
    setNotice(null);
    try {
      await resetUserPassword(row.id, next);
      setNotice(`${row.username} has a new password. Their other sessions were closed.`);
    } catch (reason) {
      setError(messageOf(reason));
    }
  };

  const turnOffTotp = async (row: UserAccount) => {
    if (!window.confirm(`Turn off 2FA for ${row.username}?`)) return;
    setError(null);
    setNotice(null);
    try {
      await disableUserTotp(row.id);
      setNotice(`2FA is off for ${row.username}.`);
      load();
    } catch (reason) {
      setError(messageOf(reason));
    }
  };

  const remove = async (row: UserAccount) => {
    if (!window.confirm(`Delete user ${row.username}?`)) return;
    setError(null);
    setNotice(null);
    try {
      await deleteUser(row.id);
      setNotice(`${row.username} deleted.`);
      load();
    } catch (reason) {
      setError(messageOf(reason));
    }
  };

  return (
    <div className="layout">
      <section className="panel">
        <div className="panel-head">
          <h3>Users</h3>
        </div>
        <p className="panel-hint">
          Viewer reads. Operator runs jobs and stops runs. Admin also manages servers, jobs,
          destinations and credentials. Super admin adds users and settings. The server enforces
          every role.
        </p>
        {error && <p className="error">{error}</p>}
        {notice && <p className="notice">{notice}</p>}
        <ul className="rows">
          {users.map((row) => (
            <li key={row.id} className="row">
              <div className="row-main">
                <div className="row-title">
                  <strong>{row.username}</strong>
                  <span className="tag">{roleLabel(row.role)}</span>
                  <span className="tag">{row.active ? "active" : "disabled"}</span>
                  {row.totp_enabled && <span className="tag">2FA</span>}
                </div>
                <p className="row-meta mono">
                  created {new Date(row.created_at).toLocaleString("en-GB")}
                </p>
              </div>
              <div className="row-actions">
                <select
                  value={row.role}
                  onChange={(event) => void changeRole(row, event.target.value)}
                  aria-label={`Role for ${row.username}`}
                >
                  {ROLES.map((value) => (
                    <option key={value} value={value}>
                      {roleLabel(value)}
                    </option>
                  ))}
                </select>
                <button className="ghost" onClick={() => void toggleActive(row)}>
                  {row.active ? "Disable" : "Enable"}
                </button>
                <button className="ghost" onClick={() => void resetPassword(row)}>
                  Reset password
                </button>
                {row.totp_enabled && (
                  <button className="ghost" onClick={() => void turnOffTotp(row)}>
                    Disable 2FA
                  </button>
                )}
                <button className="ghost danger" onClick={() => void remove(row)}>
                  Delete
                </button>
              </div>
            </li>
          ))}
        </ul>
      </section>

      <section className="panel">
        <div className="panel-head">
          <h3>Add user</h3>
        </div>
        <div className="form-grid">
          <label className="field">
            <span>User name</span>
            <input
              value={username}
              autoComplete="off"
              onChange={(event) => setUsername(event.target.value)}
            />
          </label>
          <label className="field">
            <span>Password</span>
            <input
              type="password"
              value={password}
              autoComplete="new-password"
              onChange={(event) => setPassword(event.target.value)}
            />
          </label>
          <label className="field">
            <span>Role</span>
            <select value={role} onChange={(event) => setRole(event.target.value)}>
              {ROLES.map((value) => (
                <option key={value} value={value}>
                  {roleLabel(value)}
                </option>
              ))}
            </select>
          </label>
        </div>
        <button
          className="primary"
          onClick={() => void add()}
          disabled={busy || username.trim().length < 3 || password.length < 8}
        >
          {busy ? "Saving…" : "Add user"}
        </button>
        <p className="panel-hint">
          The password needs at least 8 characters. Every change is written to the audit log.
        </p>
      </section>
    </div>
  );
}
