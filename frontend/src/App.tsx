import { useEffect, useState } from "react";
import { PAGES, Sidebar, type PageId } from "./components/Sidebar";
import { useMetricsSocket } from "./hooks/useMetricsSocket";
import { KoiPond } from "./koi/KoiPond";
import { Login } from "./pages/Login";
import { Docker } from "./pages/Docker";
import { Overview } from "./pages/Overview";
import { Activity } from "./pages/Activity";
import { Alerts } from "./pages/Alerts";
import { Hermes } from "./pages/Hermes";
import { Processes } from "./pages/Processes";
import { Security } from "./pages/Security";
import { Services } from "./pages/Services";
import { Terminal } from "./pages/Terminal";
import { api } from "./services/api";
import { AuthProvider, useAuth } from "./services/auth";
import type { SystemInfo } from "./services/types";

function pageFromHash(): PageId {
  const id = location.hash.slice(1);
  return PAGES.some((p) => p.id === id) ? (id as PageId) : "overview";
}

function Cockpit() {
  const { me, logout } = useAuth();
  const [page, setPage] = useState<PageId>(pageFromHash);
  const [info, setInfo] = useState<SystemInfo | null>(null);
  const { latest, series, state, agentError, docker, processes, services, alerts } = useMetricsSocket(Boolean(me));

  useEffect(() => {
    const onHash = () => setPage(pageFromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    if (state === "live" && !info) api.get<SystemInfo>("/api/system/info").then(setInfo).catch(() => undefined);
  }, [state, info]);

  const select = (id: PageId) => {
    location.hash = id;
    setPage(id);
  };

  if (!me) return null;
  return (
    <div className="mx-auto flex max-w-[1500px] flex-col gap-4 p-4 lg:flex-row">
      <Sidebar
        current={page}
        onSelect={select}
        hostname={info?.hostname}
        username={me.username}
        socket={state}
        onLogout={logout}
        alerts={alerts ? { active: alerts.active, critical: alerts.by_severity.critical ?? 0 } : undefined}
      />
      <main className="min-w-0 flex-1">
        {page === "overview" ? (
          <Overview latest={latest} series={series} info={info} agentError={agentError} />
        ) : page === "docker" ? (
          <Docker docker={docker} isAdmin={me.role === "admin"} />
        ) : page === "processes" ? (
          <Processes processes={processes} />
        ) : page === "services" ? (
          <Services services={services} isAdmin={me.role === "admin"} />
        ) : page === "alerts" ? (
          <Alerts summary={alerts} isAdmin={me.role === "admin"} />
        ) : page === "security" ? (
          <Security isAdmin={me.role === "admin"} />
        ) : page === "activity" ? (
          <Activity isAdmin={me.role === "admin"} />
        ) : page === "hermes" ? (
          <Hermes />
        ) : (
          <Terminal isAdmin={me.role === "admin"} />
        )}
      </main>
    </div>
  );
}

function Gate() {
  const { me, loading } = useAuth();
  if (loading) return null;
  return me ? <Cockpit /> : <Login />;
}

export default function App() {
  return (
    <AuthProvider>
      <KoiPond />
      <Gate />
    </AuthProvider>
  );
}
