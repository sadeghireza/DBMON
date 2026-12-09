export interface Health {
  status: string;
  version: string;
  database: string;
}

export interface Server {
  id: number;
  name: string;
  engine: string;
  version: string;
  host: string;
  port: number;
  database: string;
  is_scratch: boolean;
  enabled: boolean;
  created_at: string;
}

export interface Run {
  id: number;
  job_id: number;
  status: string;
  started_at: string;
  finished_at: string | null;
  size_bytes: number | null;
  sha256: string | null;
  artifact_path: string | null;
  log_path: string | null;
  error: string | null;
}

async function getJson<T>(path: string): Promise<T> {
  const response = await fetch(path);
  if (!response.ok) {
    throw new Error(`${path} returned ${response.status}`);
  }
  return (await response.json()) as T;
}

export const fetchHealth = () => getJson<Health>("/api/health");
export const fetchServers = () => getJson<Server[]>("/api/servers");
export const fetchRuns = () => getJson<Run[]>("/api/runs?limit=25");
