import { useEffect, useRef, useState } from "react";
import { refreshSession } from "../services/api";
import type { AlertSummary, DockerSnapshot, ProcSnapshot, Snapshot, SvcSnapshot, WsMessage } from "../services/types";

const BUFFER = 150; // 5 min a 2 s por amostra

export type LiveSeries = { t: number[]; cpu: number[]; mem: number[]; rx: number[]; tx: number[] };
export type SocketState = "connecting" | "live" | "agent-down" | "offline";

const empty = (): LiveSeries => ({ t: [], cpu: [], mem: [], rx: [], tx: [] });

export function useMetricsSocket(enabled: boolean) {
  const [latest, setLatest] = useState<Snapshot | null>(null);
  const [series, setSeries] = useState<LiveSeries>(empty);
  const [state, setState] = useState<SocketState>("connecting");
  const [agentError, setAgentError] = useState<string | null>(null);
  const [docker, setDocker] = useState<DockerSnapshot | null>(null);
  const [processes, setProcesses] = useState<ProcSnapshot | null>(null);
  const [services, setServices] = useState<SvcSnapshot | null>(null);
  const [alerts, setAlerts] = useState<AlertSummary | null>(null);
  const buf = useRef<LiveSeries>(empty());

  useEffect(() => {
    if (!enabled) return;
    let ws: WebSocket | null = null;
    let timer: number | undefined;
    let attempts = 0;
    let closed = false;

    const connect = () => {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${proto}://${location.host}/api/ws/metrics`);
      setState("connecting");

      ws.onmessage = (ev) => {
        attempts = 0;
        let msg: WsMessage;
        try {
          msg = JSON.parse(ev.data);
        } catch {
          return;
        }
        if (msg.type === "docker") {
          setDocker(msg.data);
          return;
        }
        if (msg.type === "processes") {
          setProcesses(msg.data);
          return;
        }
        if (msg.type === "services") {
          setServices(msg.data);
          return;
        }
        if (msg.type === "alerts") {
          setAlerts(msg.data);
          return;
        }
        if (msg.type === "agent_status") {
          setState("agent-down");
          setAgentError(msg.error);
          return;
        }
        const s = msg.data;
        const b = buf.current;
        if (b.t.length && b.t[b.t.length - 1] >= s.ts) return;
        b.t.push(s.ts);
        b.cpu.push(s.cpu.percent);
        b.mem.push(s.memory.percent);
        b.rx.push(s.network.rx_bps);
        b.tx.push(s.network.tx_bps);
        if (b.t.length > BUFFER) for (const k of Object.keys(b) as (keyof LiveSeries)[]) b[k].shift();
        setSeries({ t: [...b.t], cpu: [...b.cpu], mem: [...b.mem], rx: [...b.rx], tx: [...b.tx] });
        setLatest(s);
        setState("live");
        setAgentError(null);
      };

      ws.onclose = async (ev) => {
        if (closed) return;
        setState("offline");
        if (ev.code === 4401) {
          // token de acesso venceu: renova e reconecta na hora
          if (!(await refreshSession())) {
            window.dispatchEvent(new Event("koi:logged-out"));
            return;
          }
          attempts = 0;
        }
        const delay = Math.min(1000 * 2 ** attempts, 15000);
        attempts++;
        timer = window.setTimeout(connect, delay);
      };
    };

    connect();
    return () => {
      closed = true;
      window.clearTimeout(timer);
      ws?.close();
    };
  }, [enabled]);

  return { latest, series, state, agentError, docker, processes, services, alerts };
}
