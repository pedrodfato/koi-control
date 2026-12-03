export type Me = { username: string; role: "admin" | "viewer"; session_expires_at: number };

export type Disk = {
  device: string;
  mountpoint: string;
  fstype: string;
  total: number;
  used: number;
  free: number;
  percent: number;
};

export type Snapshot = {
  ts: number;
  cpu: { percent: number; per_core: number[]; load: [number, number, number] };
  memory: {
    total: number;
    available: number;
    used: number;
    percent: number;
    cached: number;
    buffers: number;
    swap_total: number;
    swap_used: number;
  };
  disks: Disk[];
  disk_io: { read_bps: number; write_bps: number };
  network: {
    rx_bps: number;
    tx_bps: number;
    interfaces: { name: string; rx_bps: number; tx_bps: number; rx_total: number; tx_total: number }[];
  };
  uptime: number;
  temperature: { max: number; readings: { sensor: string; label: string; current: number }[] } | null;
  processes: number;
};

export type SystemInfo = {
  hostname: string;
  os: string;
  kernel: string;
  arch: string;
  cpu_model: string;
  cpu_logical: number;
  cpu_physical: number | null;
  boot_time: number;
};

export type HistoryRange = "1h" | "6h" | "24h" | "7d";

export type History = {
  range: HistoryRange;
  bucket: number;
  t: number[];
  cpu: number[];
  mem_used: number[];
  mem_total: number[];
  net_rx: number[];
  net_tx: number[];
  load1: number[];
  disk_root_pct: (number | null)[];
};

export type WsMessage =
  | { type: "snapshot"; data: Snapshot }
  | { type: "agent_status"; ok: false; error: string }
  | { type: "docker"; data: DockerSnapshot }
  | { type: "processes"; data: ProcSnapshot }
  | { type: "services"; data: SvcSnapshot }
  | { type: "alerts"; data: AlertSummary };

export type DockerStats = {
  cpu_percent: number;
  mem_used: number;
  mem_limit: number;
  mem_percent: number;
  net_rx_bps: number;
  net_tx_bps: number;
  blk_read_bps: number;
  blk_write_bps: number;
  pids: number;
};

export type DockerPort = { container_port: string | null; protocol: string | null; host_ip: string | null; host_port: string | null };

export type DockerContainer = {
  id: string | null;
  name: string;
  image: string | null;
  state: string | null;
  running: boolean;
  health: string;
  started_at: string | null;
  restart_count: number;
  ports: DockerPort[];
  networks: string[];
  compose_project: string | null;
  compose_service: string | null;
  stats: DockerStats | null;
};

export type DockerContainerDetail = DockerContainer & {
  image_id: string | null;
  created: string | null;
  finished_at: string | null;
  exit_code: number | null;
  restart_policy: string | null;
  health_failing_streak: number | null;
  mounts: { type: string | null; destination: string | null; rw: boolean; name: string | null }[];
  limits: Record<string, number | null>;
};

export type DockerSnapshot = { available: boolean; error: string | null; ts: number | null; containers: DockerContainer[] };

export type DockerSummary = {
  available: boolean;
  error: string | null;
  info: { version: string | null; api_version: string | null; images: number | null; cgroup_version: string | null; mem_total: number | null } | null;
  total: number;
  running: number;
  stopped: number;
  unhealthy: number;
};

export type DockerImage = { id: string | null; tags: string[]; size: number | null; created: number | null; containers: number | null; dangling: boolean };

export type DockerLogs = {
  name: string;
  tail: number;
  since_seconds: number;
  truncated: boolean;
  lines: { stream: string; ts: string | null; text: string }[];
};

export type DockerHistory = {
  bucket: number;
  t: number[];
  cpu: number[];
  mem_used: number[];
  mem_limit: number[];
  net_rx: number[];
  net_tx: number[];
  blk_read: number[];
  blk_write: number[];
};

export type Proc = {
  pid: number;
  ppid: number | null;
  name: string;
  exe_name: string | null;
  user: string | null;
  status: string;
  cpu_percent: number;
  mem_rss: number;
  mem_percent: number;
  threads: number;
  create_time: number;
  cpu_time: number;
};

export type ProcSnapshot = {
  available: boolean;
  error: string | null;
  ts: number | null;
  truncated: boolean;
  summary: { total: number; running: number; sleeping: number; zombie: number; threads: number };
  processes: Proc[];
};

export type ProcMetric = "cpu" | "mem";

export type ProcHistory = {
  range: HistoryRange;
  bucket: number;
  metric: ProcMetric;
  t: number[];
  series: { key: string; name: string; user: string; values: (number | null)[] }[];
};

export type Svc = {
  unit: string;
  description: string | null;
  load: string;
  active: string;
  sub: string;
  enabled: string | null;
  main_pid: number | null;
  exit_code: string | null;
  exit_status: number | null;
  result: string | null;
  restarts: number | null;
  active_since: number | null;
  inactive_since: number | null;
  triggered_by: string[];
};

export type SvcSnapshot = {
  available: boolean;
  error: string | null;
  ts: number | null;
  truncated: boolean;
  summary: { total: number; active: number; failed: number; inactive: number; not_loaded: number };
  highlights: string[];
  services: Svc[];
};

export type SvcEvent = { id: number; ts: number; unit: string; kind: string; detail: string | null };

export type JournalEntry = { ts: number | null; priority: number | null; pid: number | null; ident: string | null; text: string };

export type JournalLogs = { unit: string; lines: number; since_seconds: number; truncated: boolean; entries: JournalEntry[] };

export type AlertSeverity = "info" | "warning" | "high" | "critical";
export type AlertState = "open" | "acknowledged" | "resolved";
export type AlertCategory = "infrastructure" | "docker" | "services" | "security" | "hermes" | "system";

export type AlertSummary = { active: number; by_severity: Record<string, number>; by_category: Record<string, number> };

export type Alert = {
  id: number;
  rule: string;
  category: AlertCategory;
  severity: AlertSeverity;
  asset: string;
  title: string;
  description: string;
  state: AlertState;
  occurrences: number;
  opened_at: number;
  last_seen_at: number;
  acknowledged_at: number | null;
  acknowledged_by: string | null;
  resolved_at: number | null;
  resolved_by: string | null;
  evidence: Record<string, unknown>;
};

export type AlertTransition = { ts: number; actor: string; from_state: AlertState | null; to_state: AlertState; note: string | null };

export type AlertDetail = Alert & { condition_active: boolean; transitions: AlertTransition[] };

export type AlertRule = {
  id: string;
  category: AlertCategory;
  title: string;
  severity: AlertSeverity;
  fire_after: number;
  clear_after: number;
  limits: string;
  enabled: boolean;
  params: Record<string, number | boolean>;
  editable: string[];
};

export type SecurityState = "new" | "investigating" | "resolved" | "false_positive";

export type SecurityEvent = {
  id: number;
  source: string;
  type: string;
  severity: AlertSeverity;
  asset: string;
  title: string;
  description: string;
  rule: string;
  state: SecurityState;
  first_seen: number;
  last_seen: number;
  occurrences: number;
  alert_id: number | null;
  evidence: Record<string, unknown>;
};

export type SecurityTransition = { ts: number; actor: string; from_state: SecurityState | null; to_state: SecurityState; note: string | null };

export type SecurityEventDetail = SecurityEvent & { transitions: SecurityTransition[]; alert: { id: number; state: AlertState } | null };

export type AuthOverview = {
  hours: number;
  by_ip: { ip: string; failures: number; successes: number; last_ts: number; last_failure_reason: string | null }[];
  recent: { ts: number; actor: string; action: string; success: boolean; ip: string; reason: string | null }[];
};

export type ActivityCategory = "operational" | "security" | "audit";

export type ActivityItem = {
  ts: number;
  category: ActivityCategory;
  source: string;
  kind: string;
  title: string;
  detail: string | null;
  actor: string | null;
  success: boolean | null;
  ref: string | null;
};

export type ActivityPage = { items: ActivityItem[]; next_before: number | null };

export type SshOverview = {
  hours: number;
  status: { available: boolean; error: string | null; last_poll: number | null; unparsed: number; truncated: boolean };
  summary: { accepted: number; failures: number; ips_with_failures: number; invalid_users: number };
  top_ips: { ip: string; failures: number; invalid: number; accepted: number; users: number; last_ts: number }[];
  top_users: { user: string; count: number; valid: boolean }[];
  accepted: { ts: number; user: string | null; ip: string; method: string | null }[];
  hourly: { t: number; failures: number; accepted: number }[];
};

export type FirewallOverview = {
  hours: number;
  status: { available: boolean; error: string | null; last_poll: number | null; unparsed: number; truncated: boolean };
  summary: { blocks: number; sources: number; ports: number };
  top_sources: { src: string; blocks: number; ports: number; last: number }[];
  top_ports: { proto: string; dport: number | null; blocks: number; sources: number }[];
  hourly: { t: number; blocks: number }[];
};

export type HermesEvent = {
  ts: number;
  kind: string;
  platform: string | null;
  chars: number | null;
  api_calls: number | null;
  duration: number | null;
  model: string | null;
  provider: string | null;
  count: number | null;
  detail: string | null;
};

export type HermesOverview = {
  status: { available: boolean; error: string | null; last_poll: number | null; unknown: number; files: Record<string, boolean> };
  container: {
    name: string;
    running: boolean;
    state: string | null;
    health: string | null;
    started_at: string | null;
    restart_count: number;
    stats: { cpu_percent: number; mem_used: number; mem_limit: number } | null;
  } | null;
  gateway: { state: "running" | "starting" | "stopped" | "unknown"; since: number | null; platforms: number | null };
  telegram: { last_ok: number | null; last_error: number | null; degraded: boolean };
  model: string | null;
  provider: string | null;
  last_activity: number | null;
  activity_24h: {
    received: number;
    responses: number;
    provider_errors: number;
    agent_errors: number;
    telegram_errors: number;
    avg_response_seconds: number | null;
  };
  hourly: { t: number; received: number; responses: number; errors: number }[];
  restarts: { ts: number }[];
  timeline: HermesEvent[];
};

export type NotifyPolicy = { enabled: boolean; min_severity: AlertSeverity; categories: AlertCategory[]; notify_resolved: boolean };

export type NotifyState = {
  configured: boolean;
  chat: string | null;
  policy: NotifyPolicy;
  recent: {
    id: number;
    kind: "open" | "reopen" | "resolved" | "test";
    severity: AlertSeverity | null;
    title: string;
    status: "pending" | "sent" | "failed";
    created_at: number;
    sent_at: number | null;
    attempts: number;
    last_error: string | null;
  }[];
};
