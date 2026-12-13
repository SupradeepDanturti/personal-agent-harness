import "./discovery.css";
import { useContext, useState } from "react";
import type { Api, Item } from "../../api/client";
import type { Navigate } from "../../app/navigation";
import { DraftContext } from "../../lib/drafts";
import { list, txt, obj } from "../../lib/format";
import { useResource } from "../../hooks/useResource";
import { Button } from "../../components/controls";
import { Card, Feedback, Refresh } from "../../components/ui";

export function Discovery({ api, kind, navigate }: { api: Api; kind: "update" | "idea"; navigate: Navigate }) {
  const [dismissed, setDismissed] = useState(false);
  const resource = useResource(api, `/discovery?kind=${kind}&dismissed=${dismissed}`);
  const drafts = useContext(DraftContext);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [instructions, setInstructions] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [limit, setLimit] = useState(5);
  const settings = obj(resource.data.settings);
  const run = async (action: () => Promise<void>) => {
    setBusy(true); setError("");
    try { await action(); await resource.reload(); }
    catch (cause) { setError(cause instanceof Error ? cause.message : String(cause)); }
    finally { setBusy(false); }
  };
  const discuss = async (item: Item) => {
    if (!drafts) return;
    const context = await api(`/discovery/${encodeURIComponent(txt(item.id))}/discuss`, {});
    const saved = drafts.read(`discovery-draft:${txt(item.id)}`);
    let sessionId = txt(context.sessionId) || saved;
    if (!sessionId) {
      const session = await api("/chat-sessions", { title: txt(context.title).slice(0, 80) });
      sessionId = txt(session.id);
    }
    if (!sessionId) throw new Error("Could not prepare a discussion conversation");
    const key = `chat:${sessionId}`;
    const existing = drafts.read(key) || "";
    const marker = `Card: ${txt(item.id)}`;
    if (!existing.includes(marker)) {
      const combined = [existing, txt(context.draft)].filter(Boolean).join("\n\n");
      if (combined.length > 12000) throw new Error("Your existing draft is too long to add this discussion. Shorten it first; your draft has been preserved.");
      drafts.write(key, combined);
    }
    drafts.write(`discovery-draft:${txt(item.id)}`, sessionId);
    navigate("Chat", sessionId);
  };
  return <div className="discovery-content">
    <Feedback loading={resource.loading} error={resource.error || error} />
    <Card title={kind === "idea" ? "Suggested next steps" : "Agent updates"} actions={<Refresh reload={resource.reload} />}>
      <p>{kind === "idea" ? "Ideas arise from your agent's retained work. Review a draft before deciding what to do." : "Sourced updates from completed agent runs. Operational receipts and approvals remain in Inbox."}</p>
      <p>Updates and ideas are {settings.enabled === false ? "disabled" : "enabled"}. Feedback adjusts future ranking and gives no permission to act.</p>
      <div className="button-row">
        <Button label="Edit feed instructions" variant="secondary" onClick={() => { setInstructions(txt(settings.instructions)); setEnabled(settings.enabled !== false); setLimit(Number(settings.dailyLimit) || 5); setEditing(true); }} />
        <label><input type="checkbox" checked={dismissed} onChange={event => setDismissed(event.target.checked)} /> Show dismissed</label>
      </div>
      {editing && <form className="stack-form" onSubmit={event => { event.preventDefault(); void run(async () => { await api("/discovery/settings", { enabled, instructions, dailyLimit: limit }); setEditing(false); }); }}>
        <label className="native-field">Feed instructions<textarea maxLength={2000} rows={4} value={instructions} onChange={event => setInstructions(event.target.value)} /></label>
        <label><input type="checkbox" checked={enabled} onChange={event => setEnabled(event.target.checked)} /> Enable updates and ideas</label>
        <label className="native-field">Maximum cards per day<input type="number" min={1} max={10} value={limit} onChange={event => setLimit(Number(event.target.value))} /></label>
        <div className="button-row"><button type="submit" disabled={busy}>Save feed instructions</button><Button label="Cancel instructions" variant="ghost" isDisabled={busy} onClick={() => setEditing(false)} /></div>
      </form>}
    </Card>
    {!resource.loading && !list(resource.data, "items").length && <p>No {kind === "idea" ? "ideas" : "updates"} yet. Useful results and next steps from future agent work will appear here.</p>}
    {list(resource.data, "items").map(item => <Card key={txt(item.id)} title={txt(item.headline)}>
      <p>{txt(item.summary)}</p>
      {Boolean(item.proposedAction) && <p><strong>Proposed next step:</strong> {txt(item.proposedAction)}</p>}
      <details><summary>{kind === "idea" ? "Why this idea" : "Why this update"}</summary><p>{txt(item.reason)}</p></details>
      <p className="section-description">Assistant · {new Date(Number(item.createdAt)).toLocaleString()} · {txt(item.state)}{item.feedback ? ` · Feedback: ${txt(item.feedback)}` : ""}</p>
      <div className="button-row">{(item.sourceIds as string[]).map(ref => {
        const colon = ref.indexOf(":"); const sourceKind = ref.slice(0, colon); const id = ref.slice(colon + 1);
        return <button type="button" key={ref} onClick={() => sourceKind === "goal" ? navigate("Goals", id) : navigate("History", id, sourceKind)}>{ref}</button>;
      })}</div>
      <details><summary>Originating run</summary><p>Run: <code>{txt(item.runId)}</code></p>{Boolean(item.taskId) && <button type="button" onClick={() => navigate("Tasks", txt(item.taskId))}>Open originating task</button>}{Boolean(item.sessionId) && <button type="button" onClick={() => navigate("Chat", txt(item.sessionId))}>Open source conversation</button>}</details>
      <div className="button-row">
        <Button label={kind === "idea" ? "Let's do it — review draft" : "Discuss"} variant="primary" isDisabled={busy} onClick={() => void run(() => discuss(item))} />
        <Button label="More like this" variant="secondary" isDisabled={busy} onClick={() => void run(async () => { await api(`/discovery/${txt(item.id)}/feedback`, { feedback: "more" }); })} />
        <Button label={kind === "idea" ? "Not interested" : "Dismiss update"} variant="ghost" isDisabled={busy} onClick={() => void run(async () => { await api(`/discovery/${txt(item.id)}/feedback`, { feedback: kind === "idea" ? "less" : "dismiss" }); })} />
        {Boolean(item.feedback) && <Button label="Undo feedback" variant="ghost" isDisabled={busy} onClick={() => void run(async () => { await api(`/discovery/${txt(item.id)}/feedback`, { feedback: null }); })} />}
      </div>
    </Card>)}
  </div>;
}
