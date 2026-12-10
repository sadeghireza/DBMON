import { useEffect, useState } from "react";
import {
  auditCsvUrl,
  fetchAudit,
  fetchAuditOptions,
  type AuditFilters,
  type AuditOptions,
  type AuditRow,
} from "./api";
import { EmptyState } from "./ui";

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function formatAuditTime(row: AuditRow): string {
  const moment = new Date(row.local_time || row.occurred_at);
  return moment.toLocaleString(undefined, {
    timeZone: row.timezone || undefined,
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function value(value: string | null, inverse = false): string {
  if (value === null || value === "") {
    return "—";
  }
  return inverse ? `→ ${value}` : value;
}

export function AuditTable({ rows }: { rows: AuditRow[] }) {
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Time</th>
            <th>User</th>
            <th>IP</th>
            <th>Action</th>
            <th>Entity</th>
            <th>Field</th>
            <th>Old</th>
            <th>New</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.id}>
              <td className="mono">{formatAuditTime(row)}</td>
              <td>{row.username || "system"}</td>
              <td className="mono">{row.client_ip || "—"}</td>
              <td>
                <span className="tag">{row.action}</span>
              </td>
              <td>
                {row.entity_name || "—"}
                <span className="row-sub mono">
                  {row.entity_type}
                  {row.entity_id ? ` #${row.entity_id}` : ""}
                </span>
              </td>
              <td className="mono">{row.field_name || "—"}</td>
              <td className="mono">{value(row.old_value)}</td>
              <td className="mono">{value(row.new_value, true)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function AuditHistory({
  entityType,
  entityId,
}: {
  entityType: string;
  entityId: number;
}) {
  const [rows, setRows] = useState<AuditRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    fetchAudit({ entity_type: entityType, entity_id: entityId, page_size: 100 })
      .then((page) => setRows(page.items))
      .catch((reason: unknown) => setError(messageOf(reason)));
  }, [entityType, entityId]);
  if (error) {
    return <p className="error">{error}</p>;
  }
  if (rows.length === 0) {
    return <p className="hint">No audit history for this entity yet.</p>;
  }
  return <AuditTable rows={rows} />;
}

export function AuditView() {
  const [options, setOptions] = useState<AuditOptions>({
    users: [],
    actions: [],
    entity_types: [],
  });
  const [filters, setFilters] = useState<AuditFilters>({ page: 1, page_size: 50 });
  const [applied, setApplied] = useState<AuditFilters>({ page: 1, page_size: 50 });
  const [rows, setRows] = useState<AuditRow[]>([]);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetchAuditOptions().then(setOptions).catch(() => undefined);
  }, []);

  useEffect(() => {
    fetchAudit(applied)
      .then((page) => {
        setRows(page.items);
        setTotal(page.total);
        setError(null);
      })
      .catch((reason: unknown) => setError(messageOf(reason)));
  }, [applied]);

  const set = <K extends keyof AuditFilters>(key: K, value: AuditFilters[K]) =>
    setFilters((current) => ({ ...current, [key]: value }));

  const apply = () => setApplied({ ...filters, page: 1 });
  const pages = Math.max(1, Math.ceil(total / (applied.page_size ?? 50)));
  const page = applied.page ?? 1;

  return (
    <div className="stack">
      <section className="panel">
        <div className="panel-head">
          <div>
            <h3>Audit log</h3>
            <p className="panel-hint">
              Append-only. One row for each changed field. Secret values stay masked.
            </p>
          </div>
          <a className="button ghost" href={auditCsvUrl(applied)}>
            Export CSV
          </a>
        </div>
        <div className="audit-filters">
          <label>
            <span className="label">User</span>
            <select
              value={filters.username ?? ""}
              onChange={(event) => set("username", event.target.value)}
            >
              <option value="">All users</option>
              {options.users.map((item) => (
                <option key={item} value={item}>
                  {item}
                </option>
              ))}
            </select>
          </label>
          <label>
            <span className="label">Entity type</span>
            <select
              value={filters.entity_type ?? ""}
              onChange={(event) => set("entity_type", event.target.value)}
            >
              <option value="">All entities</option>
              {options.entity_types.map((item) => (
                <option key={item} value={item}>
                  {item}
                </option>
              ))}
            </select>
          </label>
          <label>
            <span className="label">Action</span>
            <select
              value={filters.action ?? ""}
              onChange={(event) => set("action", event.target.value)}
            >
              <option value="">All actions</option>
              {options.actions.map((item) => (
                <option key={item} value={item}>
                  {item}
                </option>
              ))}
            </select>
          </label>
          <label>
            <span className="label">From</span>
            <input
              type="date"
              value={filters.date_from ?? ""}
              onChange={(event) => set("date_from", event.target.value)}
            />
          </label>
          <label>
            <span className="label">To</span>
            <input
              type="date"
              value={filters.date_to ?? ""}
              onChange={(event) => set("date_to", event.target.value)}
            />
          </label>
          <label className="audit-search">
            <span className="label">Entity name</span>
            <input
              value={filters.search ?? ""}
              onChange={(event) => set("search", event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") {
                  apply();
                }
              }}
              placeholder="Search name"
            />
          </label>
          <button className="primary" onClick={apply}>
            Apply filters
          </button>
        </div>
        {error && <p className="error">{error}</p>}
        {rows.length === 0 ? (
          <EmptyState>No audit row matches these filters.</EmptyState>
        ) : (
          <AuditTable rows={rows} />
        )}
        <div className="audit-pager">
          <span className="row-sub mono">
            {total} rows · page {page} of {pages}
          </span>
          <button
            className="ghost"
            disabled={page <= 1}
            onClick={() => setApplied({ ...applied, page: page - 1 })}
          >
            Previous
          </button>
          <button
            className="ghost"
            disabled={page >= pages}
            onClick={() => setApplied({ ...applied, page: page + 1 })}
          >
            Next
          </button>
        </div>
      </section>
    </div>
  );
}
