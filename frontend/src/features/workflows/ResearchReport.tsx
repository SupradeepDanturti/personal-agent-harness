import { createContext, useContext, useEffect, useRef, useState } from "react";
import { ArtifactEditor } from "./ArtifactEditor";
import { useResource } from "../../hooks/useResource";
import "./report.css";
import type { Api, Item } from "../../api/client";
import { workspaceUrl, type Navigate } from "../../app/navigation";
import { Button } from "../../components/controls";
import { list, obj, txt } from "../../lib/format";

export const OpenReport = createContext<((path: string) => void) | null>(null);

function ReportSources({ sources }: { sources: Item[] }) {
  const links = sources.flatMap(source => {
    try {
      const url = new URL(txt(source.url));
      if (!["https:", "http:"].includes(url.protocol) || url.username || url.password) return [];
      return [<li key={url.href}><a href={url.href} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">
        {txt(source.label) || "Source"} ({url.host})
      </a></li>];
    } catch {
      return [];
    }
  });
  return links.length ? <section className="report-sources" aria-label="Sources">
    <strong>Sources</strong>
    <ul>{links}</ul>
  </section> : null;
}

export function ArtifactPanel({ api, path, close, navigate }: { api: Api; path: string; close: () => void; navigate: Navigate }) {
  const file = useResource(api, "/files/read?path=" + encodeURIComponent(path));
  const panel = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = panel.current!;
    const compact = matchMedia("(max-width: 1120px)");
    function display() {
      element.close();
      if (compact.matches) element.showModal();
      else element.show();
    }
    display();
    compact.addEventListener("change", display);
    return () => { compact.removeEventListener("change", display); element.close(); };
  }, []);
  return <dialog ref={panel} className="report-panel" aria-label="Research artifact"
    onCancel={event => { event.preventDefault(); close(); }}
    onKeyDown={event => { if (event.key === "Escape") { event.preventDefault(); close(); } }}>
    <header><strong>{path.startsWith("reports/workflow-") ? "Research report" : path.split("/").pop()}</strong><ReportDownload api={api} path={path} inPanel />
      <button type="button" aria-label="Close artifact" onClick={close}>×</button>
    </header>
    {file.loading ? <p role="status">Opening artifact…</p> : file.error ?
      <div role="alert">{file.error} <button onClick={() => void file.reload()}>Retry</button></div> :
      <ArtifactEditor api={api} path={path} initial={txt(file.data.content)} sha={txt(file.data.sha256)} close={close} navigate={navigate} />}
    {!file.loading && !file.error && <ReportSources sources={list(file.data, "reportSources")} />}
  </dialog>;
}

export function ReportDownload({ api, path, inPanel = false }: { api: Api; path: string; inPanel?: boolean }) {
  const open = useContext(OpenReport);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const download = async () => {
    setBusy(true);
    setError("");
    try {
      const report = await api(`/files/read?path=${encodeURIComponent(path)}`);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(new Blob([txt(report.content)], { type: "text/plain;charset=utf-8" }));
      link.download = path.split("/").pop() || "research.md";
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not read report.");
    } finally {
      setBusy(false);
    }
  };
  return <div className="button-row">
    {!inPanel && open && <button type="button" className="report-card" aria-label="Open research artifact" onClick={() => open(path)}>
      <span>{path.endsWith(".html") ? "HTML" : "MD"}</span><strong>{path.startsWith("reports/workflow-") ? "Research report" : path.split("/").pop()}</strong><span aria-hidden="true">›</span>
    </button>}
    <Button label={inPanel ? "Download" : path.endsWith(".html") ? "Download HTML report" : "Download Markdown report"} isDisabled={busy} onClick={() => void download()} />
    {error && <span role="alert">{error}</span>}
  </div>;
}

export function ResearchReport({ api, research }: { api: Api; research: Item }) {
  const id = txt(research.workflowId);
  const [current, setCurrent] = useState<Item | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState("");
  async function retry() {
    setRetrying(true);
    setRetryError("");
    try {
      setCurrent(await api("/workflows/" + encodeURIComponent(id) + "/retry", {}));
    } catch (error) {
      setRetryError(String(error));
    } finally {
      setRetrying(false);
    }
  }
  const item = current ?? research;
  const status = txt(item.status);
  const stages = list(item, "nodes");
  const done = stages.filter(stage => obj(stage.task).status === "completed").length;
  useEffect(() => {
    if (status !== "running" && status !== "queued") return;
    let stale = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const data = await api(`/workflows/${encodeURIComponent(id)}`);
        if (!stale) setCurrent(data);
      } catch {
        if (!stale) setCurrent({ status, unavailable: true });
      } finally {
        if (!stale) timer = setTimeout(poll, 4000);
      }
    };
    void poll();
    return () => { stale = true; clearTimeout(timer); };
  }, [api, id, status]);
  return <div className="record-body">
    <div className="record-meta" role="status">
      <a href={workspaceUrl("Workflows", id)}>View research workflow</a>
      <span>{item.unavailable ? "Reconnecting…" : item.modelBudget ? "Waiting for model budget" : status}{stages.length ? ` · ${done}/${stages.length} stages` : ""}</span>
    </div>
    {status === "failed" && <Button label="Retry report" isDisabled={retrying} onClick={() => void retry()} />}
    {retryError && <span role="alert">{retryError}</span>}
    {Boolean(item.reportPath) && <ReportDownload api={api} path={txt(item.reportPath)} />}
  </div>;
}
