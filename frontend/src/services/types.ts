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

export type WsMessage = { type: "snapshot"; data: Snapshot } | { type: "agent_status"; ok: false; error: string };
