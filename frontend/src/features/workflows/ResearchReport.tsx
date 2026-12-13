import { useEffect, useState } from "react";
import type { Api, Item } from "../../api/client";
import { workspaceUrl } from "../../app/navigation";
import { Button } from "../../components/controls";
import { list, obj, txt } from "../../lib/format";

export function ReportDownload({ api, path }: { api: Api; path: string }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const download = async () => {
    setBusy(true);
    setError("");
    try {
      const report = await api(`/files/read?path=${encodeURIComponent(path)}`);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(new Blob([txt(report.content)], { type: "text/markdown;charset=utf-8" }));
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
    <Button label="Download Markdown report" isDisabled={busy} onClick={() => void download()} />
    {error && <span role="alert">{error}</span>}
  </div>;
}

export function ResearchReport({ api, research }: { api: Api; research: Item }) {
  const id = txt(research.workflowId);
  const [current, setCurrent] = useState<Item | null>(null);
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
    {Boolean(item.reportPath) && <ReportDownload api={api} path={txt(item.reportPath)} />}
  </div>;
}
