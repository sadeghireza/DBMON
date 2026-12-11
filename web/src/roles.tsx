import { createContext, useContext } from "react";

export type Role = "viewer" | "operator" | "admin" | "superadmin";

const RANK: Record<Role, number> = {
  viewer: 10,
  operator: 20,
  admin: 30,
  superadmin: 40,
};

export const ROLE_LABEL: Record<Role, string> = {
  viewer: "Viewer",
  operator: "Operator",
  admin: "Admin",
  superadmin: "Super admin",
};

/** The server enforces this. The panel only hides what the role cannot use. */
export type Ability =
  | "read"
  | "run"
  | "stop"
  | "manage"
  | "manage_agents"
  | "settings"
  | "users";

const MINIMUM: Record<Ability, Role> = {
  read: "viewer",
  run: "operator",
  stop: "operator",
  manage: "admin",
  manage_agents: "admin",
  settings: "superadmin",
  users: "superadmin",
};

export function can(role: string | null | undefined, ability: Ability): boolean {
  if (!role || !(role in RANK)) return false;
  return RANK[role as Role] >= RANK[MINIMUM[ability]];
}

export function roleLabel(role: string | null | undefined): string {
  if (!role || !(role in ROLE_LABEL)) return "unknown";
  return ROLE_LABEL[role as Role];
}

export const RoleContext = createContext<{ role: string }>({ role: "viewer" });

export function useRole(): { role: string; can: (ability: Ability) => boolean } {
  const { role } = useContext(RoleContext);
  return { role, can: (ability) => can(role, ability) };
}
