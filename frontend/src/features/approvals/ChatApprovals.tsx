import { useEffect, useRef, useState } from "react";
import type { Api, Item } from "../../api/client";
import { Icon } from "../../components/Icon";
import { list, obj, pretty, time, txt } from "../../lib/format";
import { ReconcileAction } from "./Approvals";
import "./chat-approvals.css";

function actionable(item: Item) {
  return item.status === "uncertain" || (item.status === "pending" && Number(item.expiresAt) > Date.now());
}

const outcomes: Record<string, string> = {
  pending: "Pending approval", approved: "Approved, awaiting execution", executing: "Executing",
  completed: "Completed", rejected: "Rejected", expired: "Expired", uncertain: "Outcome uncertain", failed: "Failed",
};

export function ApprovalReceipt({ api, item }: { api: Api; item: Item }) {
  const [open, setOpen] = useState(false);
  const [details, setDetails] = useState("");
  useEffect(() => {
    if (!open) return;
    let stale = false;
    setDetails("Loading…");
    api("/approvals/" + encodeURIComponent(txt(item.id)))
      .then(record => { if (!stale) setDetails(pretty(record)); })
      .catch(() => { if (!stale) setDetails("Could not load details. Close and reopen to retry."); });
    return () => { stale = true; };
  }, [api, item.id, item.status, item.summary, open]);
  return <details className="approval-receipt" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary><strong>{outcomes[txt(item.status)] ?? "Status unavailable"}</strong> · {txt(item.summary) || txt(item.kind)} · Details</summary>
    {open && <pre tabIndex={0}>{details}</pre>}
  </details>;
}

export function ChatApprovals({ api, onChange }: { api: Api; onChange: () => void }) {
  const [items, setItems] = useState<Item[]>([]);
  const [selected, select] = useState("");
  const [dismissed, dismiss] = useState<string[]>([]);
  const [receipt, setReceipt] = useState<Item | null>(null);
  const [error, setError] = useState("");
  const [offline, setOffline] = useState(false);
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const version = useRef(0);
  const pending = items.filter(actionable);
  const current = pending.find(item => item.id === selected);
  const visible = receipt ?? current;
  const hide = () => {
    if (lock.current) return;
    dismiss(pending.map(item => txt(item.id)));
    setReceipt(null);
    select("");
    setError("");
  };

  async function refresh() {
    const request = ++version.current;
    try {
      const records: Item[] = [];
      let before = "";
      do {
        const page = await api("/approvals?blocking=true&limit=100" + (before ? "&before=" + encodeURIComponent(before) : ""));
        if (request !== version.current) return;
        records.push(...list(page, "approvals").filter(actionable));
        before = txt(page.nextBefore);
      } while (before);
      setItems(records.reverse());
      setOffline(false);
    } catch {
      if (request === version.current) setOffline(true);
    }
  }

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>;
    let stopped = false;
    const poll = async () => {
      if (!document.hidden && !lock.current) await refresh();
      if (!stopped) timer = setTimeout(poll, 3500);
    };
    function inspect(event: Event) {
      if (lock.current) return;
      setReceipt(null);
      setError("");
      dismiss([]);
      select((event as CustomEvent<string>).detail);
      void refresh();
    }
    const wake = () => { if (!document.hidden && !lock.current) void refresh(); };
    void poll();
    window.addEventListener("review-approval", inspect);
    document.addEventListener("visibilitychange", wake);
    return () => {
      stopped = true;
      version.current++;
      clearTimeout(timer);
      window.removeEventListener("review-approval", inspect);
      document.removeEventListener("visibilitychange", wake);
    };
  }, [api]);

  useEffect(() => {
    if (busy || receipt || current) return;
    const next = items.find(item => actionable(item) && !dismissed.includes(txt(item.id)));
    select(txt(next?.id));
    setError("");
  }, [busy, receipt, current, items, dismissed]);

  async function decide(item: Item, decision: "approved" | "rejected") {
    if (lock.current || offline || !actionable(item) || item.status !== "pending" || !item.digest) return;
    lock.current = true;
    version.current++;
    setBusy(true);
    setError("");
    try {
      const result = await api("/approvals/" + encodeURIComponent(txt(item.id)) + "/decision",
        { decision, expectedDigest: item.digest });
      if (result.id !== item.id) throw new Error("Could not verify the decision. Check the approval history.");
      onChange();
      setReceipt(result.status === "uncertain" ? null : result);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Decision unconfirmed. Check approval history before retrying.");
    } finally {
      await refresh();
      lock.current = false;
      setBusy(false);
    }
  }

  const show = (item: Item) => {
    setReceipt(null);
    setError("");
    select(txt(item.id));
    dismiss([]);
  };
  if (!visible) return pending.length ? <button type="button" className="approval-chip" onClick={() => show(pending[0])}>
    <Icon name="shield" size={16} /> Review requests ({pending.length})
  </button> : null;
  const remaining = pending.filter(item => item.id !== visible.id);
  const next = remaining.find(item => pending.indexOf(item) > pending.indexOf(visible)) ?? remaining[0];
  const uncertain = visible.status === "uncertain";
  const outcome = obj(visible.result).delivery === "not_dispatched" ? "Not sent" : txt(visible.status);
  return <section className="chat-approval" role="region" aria-label="Workspace approval"
    onKeyDown={event => { if (event.key === "Escape") hide(); }}>
    <div className="approval-heading">
      <Icon name="shield" size={16} />
      <strong role="status">{uncertain ? "Check the outcome" : receipt ? "Action " + outcome : "Approval requested"}</strong>
      {next && <button type="button" disabled={busy} onClick={() => show(next)}>Next request ({remaining.length})</button>}
      <button type="button" onClick={hide} disabled={busy}>{receipt && !uncertain ? "Done" : "Later"}</button>
    </div>
    <div key={txt(visible.id)} className="approval-copy">
      <h3>{txt(visible.summary) || txt(visible.kind)}</h3>
      <p>{txt(visible.kind)} · {visible.taskId ? "Task " + txt(visible.taskId) : "Workspace action"}
        {!receipt && !uncertain && " · Expires " + time(visible.expiresAt)}</p>
      <pre tabIndex={0}>{pretty(visible.payload)}</pre>
      <details><summary>Action fingerprint</summary><code>{txt(visible.digest)}</code></details>
      {Boolean(visible.error) && <p role="alert">{txt(visible.error)}</p>}
      {Boolean(visible.result) && <details><summary>Execution result</summary><pre>{pretty(visible.result)}</pre></details>}
      {uncertain && <ReconcileAction item={visible} api={api} reload={async () => {
        setReceipt(await api("/approvals/" + encodeURIComponent(txt(visible.id))));
        onChange();
        await refresh();
      }} />}
    </div>
    {(offline || error) && <p role="alert">{error || "Reconnecting to check this request…"}</p>}
    {!receipt && !uncertain && <div className="approval-buttons" key={"decision-" + txt(visible.id)}>
      <button type="button" disabled={busy || offline} onClick={() => void decide(visible, "rejected")}>Reject</button>
      <button type="button" disabled={busy || offline} onClick={() => void decide(visible, "approved")}>{busy ? "Checking…" : "Approve this exact action"}</button>
    </div>}
  </section>;
}
