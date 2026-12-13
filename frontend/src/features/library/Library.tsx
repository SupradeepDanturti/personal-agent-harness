import { useState } from "react";
import { Button, TextInput } from "../../components/controls";
import { type Api } from "../../api/client";
import { type Navigate, type View } from "../../app/navigation";
import { useResource } from "../../hooks/useResource";
import { useAction } from "../../hooks/useAction";
import { txt, list } from "../../lib/format";
import { Card, Empty, Feedback, Refresh } from "../../components/ui";

export function Library({ api, navigate, selectedId }: { api: Api; navigate: Navigate; selectedId?: string }) {
  const resource = useResource(api, selectedId ? `/spaces/${encodeURIComponent(selectedId)}` : "/spaces");
  const action = useAction(resource.reload);
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState("all");
  const [sort, setSort] = useState("updatedAt");
  const [grid, setGrid] = useState(false);
  const [title, setTitle] = useState("");
  const [linkKind, setLinkKind] = useState("chat");
  const [recordId, setRecordId] = useState("");
  const items = (selectedId ? (resource.data.id ? [resource.data] : []) : list(resource.data, "spaces")).filter(item => txt(item.title).toLowerCase().includes(query.toLowerCase())).sort((a, b) => sort === "title" ? txt(a.title).localeCompare(txt(b.title)) : Number(b[sort]) - Number(a[sort]));
  return <>
    <Feedback loading={resource.loading} error={resource.error || action.error} notice={action.notice} />
    {selectedId && <Button label="Back to spaces" onClick={() => navigate("Library")} />}
    <Card title="Spaces" actions={<Refresh reload={resource.reload} />}>
      <TextInput label="Search spaces" value={query} onChange={setQuery} />
      <div className="button-row">
        <label>Record type <select value={kind} onChange={event => setKind(event.target.value)}><option value="all">All types</option><option value="chat">Chats</option><option value="document">Documents</option><option value="artifact">Artifacts</option><option value="goal">Goals</option></select></label>
        <label>Sort spaces <select value={sort} onChange={event => setSort(event.target.value)}><option value="updatedAt">Last modified</option><option value="openedAt">Last opened</option><option value="createdAt">Last created</option><option value="title">Title</option></select></label>
        <Button label={grid ? "Show list" : "Show grid"} onClick={() => setGrid(!grid)} />
      </div>
      <p>Your assistant can create spaces and link related work during a conversation. Original records remain on their existing pages.</p>
      <div className="button-row"><Button label="Browse conversations" onClick={() => navigate("Chat")} /><Button label="Browse documents" onClick={() => navigate("Memory")} /><Button label="Browse artifacts" onClick={() => navigate("Files")} /><Button label="Browse goals" onClick={() => navigate("Goals")} /></div>
    </Card>
    {!items.length && !resource.loading && <Empty title="No matching spaces">Ask your assistant to organize a project, or create a space below.</Empty>}
    <section className={grid ? "library-grid" : "record-list"} aria-label="Project spaces">{items.map(item => <Card key={txt(item.id)} title={txt(item.title)}>
      <p>{txt(item.description)}</p><p>{item.creator === "assistant" ? "Created by your assistant" : "Created by you"}{item.ownerEdited ? " - Owner changes protected" : ""} - Revision {txt(item.revision)}</p>
      {!selectedId && <Button label="Open space" onClick={() => navigate("Library", txt(item.id))} />}
      <Button label="Rename space" onClick={() => { const next = window.prompt("Space title", txt(item.title)); if (next?.trim()) void action.run(() => api(`/spaces/${encodeURIComponent(txt(item.id))}`, { title: next, expectedRevision: item.revision }, "PATCH")); }} />
      <ul>{list(item, "links").filter(link => kind === "all" || link.kind === kind).map(link => <li key={`${link.kind}:${link.recordId}`}>
        <Button label={`${txt(link.kind)}: ${txt(link.title)}`} onClick={() => navigate(txt(link.view) as View, txt(link.id))} />
        <span>{link.creator === "assistant" ? "Added by assistant" : "Added by you"}</span>
        {link.sourceSessionId ? <Button label="Open link source" onClick={() => navigate("Chat", txt(link.sourceSessionId))} /> : <span>Source unavailable</span>}
        <Button label={`Remove ${txt(link.title)} from space`} onClick={() => void action.run(() => api(`/spaces/${encodeURIComponent(txt(item.id))}`, { expectedRevision: item.revision, remove: [{kind: link.kind, id: link.recordId}] }, "PATCH"))} />
      </li>)}</ul>
      {selectedId && <form className="stack-form" onSubmit={event => { event.preventDefault(); void action.run(async () => { await api(`/spaces/${encodeURIComponent(txt(item.id))}`, { expectedRevision: item.revision, links: [{ kind: linkKind, id: recordId.trim() }] }, "PATCH"); setRecordId(""); }); }}>
        <label>Link type <select value={linkKind} onChange={event => setLinkKind(event.target.value)}><option value="chat">Chat</option><option value="document">Document</option><option value="artifact">Artifact</option><option value="goal">Goal</option></select></label>
        <TextInput label="Existing record ID or artifact path" value={recordId} onChange={setRecordId} />
        <button className="workspace-button workspace-button-secondary" type="submit" disabled={action.busy || !recordId.trim()}>Add existing record</button>
      </form>}
      {kind !== "all" && list(item, "links").length > 0 && !list(item, "links").some(link => link.kind === kind) && <p>No links match this record type.</p>}
      {!list(item, "links").length && <p>No available linked records. Removed or forgotten sources are withheld.</p>}
    </Card>)}</section>
    <Card title="Create a space"><TextInput label="Space title" value={title} onChange={setTitle} /><Button label="Create space" isDisabled={action.busy || !title.trim()} onClick={() => void action.run(async () => { await api("/spaces", { title }); setTitle(""); })} /></Card>
  </>;
}
