import type { ReactNode } from "react";

export type IconName =
  | "dashboard"
  | "runs"
  | "jobs"
  | "servers"
  | "storage"
  | "agents"
  | "settings"
  | "lock"
  | "power";

const PATHS: Record<IconName, ReactNode> = {
  dashboard: (
    <>
      <rect x="3" y="3" width="7" height="7" rx="1" />
      <rect x="14" y="3" width="7" height="4" rx="1" />
      <rect x="14" y="11" width="7" height="10" rx="1" />
      <rect x="3" y="14" width="7" height="7" rx="1" />
    </>
  ),
  runs: (
    <>
      <path d="M4 6h16M4 12h16M4 18h10" />
      <circle cx="18" cy="18" r="2.5" />
    </>
  ),
  jobs: (
    <>
      <path d="M4 7h16M4 12h16M4 17h16" />
      <circle cx="7" cy="7" r="1.4" />
      <circle cx="7" cy="12" r="1.4" />
      <circle cx="7" cy="17" r="1.4" />
    </>
  ),
  servers: (
    <>
      <rect x="3" y="4" width="18" height="6" rx="1.5" />
      <rect x="3" y="14" width="18" height="6" rx="1.5" />
      <path d="M7 7h.01M7 17h.01" />
    </>
  ),
  storage: (
    <>
      <path d="M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3Z" />
      <path d="M4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6" />
      <path d="M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3" />
    </>
  ),
  agents: (
    <>
      <rect x="6" y="6" width="12" height="12" rx="2" />
      <path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4" />
    </>
  ),
  settings: (
    <>
      <path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0" />
      <circle cx="16" cy="6" r="2" />
      <circle cx="10" cy="12" r="2" />
      <circle cx="18" cy="18" r="2" />
    </>
  ),
  lock: (
    <>
      <rect x="5" y="11" width="14" height="10" rx="2" />
      <path d="M8 11V8a4 4 0 0 1 8 0v3" />
    </>
  ),
  power: (
    <>
      <path d="M12 3v8" />
      <path d="M7 6.5a8 8 0 1 0 10 0" />
    </>
  ),
};

export function Icon({ name, size = 16 }: { name: IconName; size?: number }) {
  return (
    <svg
      className="icon"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {PATHS[name]}
    </svg>
  );
}

const OK = new Set([
  "ok",
  "succeeded",
  "verified",
  "verified_remote",
  "passed",
  "sent",
  "paired",
  "enabled",
  "healthy",
]);
const DOWN = new Set(["failed", "timed_out", "error", "revoked", "down"]);
const WARN = new Set([
  "pending",
  "warn",
  "stale",
  "waiting",
  "not_set",
  "not set",
  "missing",
]);
const INFO = new Set(["running", "info"]);

export function toneOf(status: string): "ok" | "warn" | "down" | "info" | "quiet" {
  if (OK.has(status)) {
    return "ok";
  }
  if (DOWN.has(status)) {
    return "down";
  }
  if (WARN.has(status)) {
    return "warn";
  }
  if (INFO.has(status)) {
    return "info";
  }
  return "quiet";
}

export function StatusChip({
  status,
  label,
}: {
  status: string;
  label?: string;
}) {
  const tone = toneOf(status);
  return (
    <span className={`chip ${tone}`}>
      <span className="dot" />
      {label ?? status.replaceAll("_", " ")}
    </span>
  );
}

export function EmptyState({
  children,
  action,
}: {
  children: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="empty-state">
      <p className="empty">{children}</p>
      {action}
    </div>
  );
}
