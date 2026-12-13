import { useEffect, useMemo, useRef, useState } from "react";
import { ApiError, type Api, type Item } from "../../api/client";
import { useDraft } from "../../lib/drafts";
import { list, txt } from "../../lib/format";

const limit = 8192;
const supported = /\.(txt|md|markdown|csv|json)$/i;

export function useChatAttachments(api: Api, sessionId: string, refreshKey: unknown) {
  const draft = useDraft(`chat-attachments:${sessionId}`);
  const ids = useMemo<string[]>(() => {
    try {
      const parsed: unknown = JSON.parse(draft.value || "[]");
      return Array.isArray(parsed) && parsed.every((value) => typeof value === "string") ? parsed : [];
    } catch { return []; }
  }, [draft.value]);
  const [items, setItems] = useState<Item[]>([]);
  const [resolved, setResolved] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const generation = useRef(0);
  const lock = useRef(false);
  const key = `${sessionId}:${ids.join(",")}`;
  const path = `/chat-sessions/${encodeURIComponent(sessionId)}/attachments`;
  const write = (values: string[]) => draft.write(values.length ? JSON.stringify(values) : undefined);

  useEffect(() => {
    generation.current++;
    lock.current = false;
    setBusy(false);
    setError("");
    return () => { generation.current++; };
  }, [api, sessionId]);

  useEffect(() => {
    let stale = false;
    if (!ids.length) { setItems([]); setResolved(key); return; }
    Promise.all(ids.map(async (id) => {
      try { return await api(`${path}/${encodeURIComponent(id)}`); }
      catch (cause) { return { id, unavailable: true, error: cause instanceof Error ? cause.message : "Attachment unavailable" }; }
    })).then((values) => { if (!stale) { setItems(values); setResolved(key); } });
    return () => { stale = true; };
  }, [api, key, refreshKey]);

  const add = async (source: File | string) => {
    if (lock.current || !sessionId) return;
    if (ids.length >= 3) { setError("Choose at most 3 attachments."); return; }
    lock.current = true;
    const version = generation.current;
    setBusy(true);
    setError("");
    const requestId = crypto.randomUUID();
    let pendingUpload = false;
    try {
      let body: Item;
      if (typeof source === "string") body = { path: source, requestId };
      else {
        if (!supported.test(source.name)) throw new Error("Choose a text, Markdown, CSV or JSON file.");
        if (source.size > limit) throw new Error("Attachment exceeds the 8 KiB limit.");
        let content: string;
        try { content = new TextDecoder("utf-8", { fatal: true }).decode(await source.arrayBuffer()); }
        catch { throw new Error("Attachment must be UTF-8 text."); }
        body = { name: source.name, content, requestId };
      }
      if (version !== generation.current) return;
      let result: Item;
      pendingUpload = true;
      try { result = await api(path, body); }
      catch (cause) {
        if (cause instanceof ApiError && cause.status >= 400 && cause.status < 500) throw cause;
        const recovered = await api(`${path}/${requestId}`).catch(() => null);
        if (!recovered) throw new Error("Could not confirm the attachment upload. Select the file again to retry.");
        result = recovered;
      }
      pendingUpload = false;
      if (version !== generation.current) {
        await api(`${path}/${requestId}`, undefined, "DELETE").catch(() => {});
        return;
      }
      if (Number(result.size) + items.reduce((total, item) => total + Number(item.size || 0), 0) > limit) {
        await api(`${path}/${requestId}`, undefined, "DELETE");
        throw new Error("Attachments must total at most 8 KiB per message.");
      }
      write([...ids, txt(result.id)]);
    } catch (cause) {
      if (version === generation.current) setError(cause instanceof Error ? cause.message : "Couldn't attach this file.");
      if (pendingUpload) await api(`${path}/${requestId}`, undefined, "DELETE").catch(() => {});
    } finally {
      if (version === generation.current) { lock.current = false; setBusy(false); }
    }
  };

  const remove = async (id: string) => {
    if (lock.current) return;
    const version = generation.current;
    lock.current = true;
    setBusy(true);
    setError("");
    try {
      await api(`${path}/${encodeURIComponent(id)}`, undefined, "DELETE").catch((cause: unknown) => {
        if (!(cause instanceof ApiError) || ![400, 404].includes(cause.status)) throw cause;
      });
      if (version === generation.current) write(ids.filter((value) => value !== id));
    } catch (cause) {
      if (version === generation.current) setError(cause instanceof Error ? cause.message : "Couldn't remove the attachment.");
    } finally {
      if (version === generation.current) { lock.current = false; setBusy(false); }
    }
  };

  return { ids, items: resolved === key ? items : [], busy, error, add, remove,
    ready: !busy && (!ids.length || (resolved === key && items.length === ids.length && items.every((item) => !item.unavailable))),
    clear: () => write([]) };
}

type AttachmentState = ReturnType<typeof useChatAttachments>;

export function ComposerAttachments({ api, sessionId, disabled, attachments, onEdit }: {
  api: Api; sessionId: string; disabled: boolean; attachments: AttachmentState; onEdit: () => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const workspaceTrigger = useRef<HTMLButtonElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  const [workspaceOpen, setWorkspaceOpen] = useState(false);
  const [folder, setFolder] = useState("");
  const [folderDraft, setFolderDraft] = useState("");
  const [entries, setEntries] = useState<Item[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  useEffect(() => { setWorkspaceOpen(false); setFolder(""); setFolderDraft(""); }, [sessionId]);
  useEffect(() => {
    if (!workspaceOpen) return;
    let stale = false;
    setLoading(true);
    setError("");
    api(`/files?path=${encodeURIComponent(folder)}`)
      .then((data) => { if (!stale) setEntries(list(data, "entries")); })
      .catch((cause: unknown) => { if (!stale) setError(cause instanceof Error ? cause.message : "Couldn't read the workspace folder."); })
      .finally(() => { if (!stale) setLoading(false); });
    return () => { stale = true; };
  }, [api, folder, workspaceOpen]);
  useEffect(() => { if (workspaceOpen) folderInput.current?.focus(); }, [workspaceOpen]);
  const close = () => { setWorkspaceOpen(false); workspaceTrigger.current?.focus(); };
  const blocked = disabled || attachments.busy;

  return <div className="composer-attachments">
    <div className="composer-attachment-actions">
      <input ref={input} type="file" accept=".txt,.md,.markdown,.csv,.json,text/plain,text/markdown,text/csv,application/json" hidden onChange={(event) => {
        const file = event.target.files?.[0];
        event.target.value = "";
        if (file && !blocked) { onEdit(); void attachments.add(file); }
      }} />
      <button className="composer-tool" title="Attach file" aria-label="Attach file" aria-describedby="attachment-help" type="button" disabled={blocked || attachments.ids.length >= 3} onClick={() => input.current?.click()}><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M20 12 11 21a6 6 0 0 1-8-8L13 3a4 4 0 0 1 6 6L9 19a2 2 0 0 1-3-3l9-9"/></svg></button>
      <button className="composer-tool" title="Attach workspace file" aria-label="Attach workspace file" aria-describedby="attachment-help" type="button" ref={workspaceTrigger} aria-expanded={workspaceOpen} disabled={blocked || attachments.ids.length >= 3} onClick={() => setWorkspaceOpen((value) => !value)}><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM9 13h6m-3-3v6"/></svg></button>
      <small id="attachment-help" className="visually-hidden">UTF-8 text, Markdown, CSV or JSON. Up to 3 files, 8 KiB total.</small>
    </div>
    {attachments.busy && <p role="status">Preparing attachment...</p>}
    {attachments.error && <p role="alert">{attachments.error}</p>}
    {attachments.ids.length > 0 && <ul aria-label="Draft attachments">{attachments.ids.map((id) => {
      const item = attachments.items.find((entry) => entry.id === id);
      return <li key={id}><details><summary>{item?.unavailable ? "Attachment unavailable" : txt(item?.name) || "Checking attachment..."}{item?.size ? ` (${Number(item.size)} bytes)` : ""}</summary>
        {item?.unavailable ? <p>{txt(item.error)}</p> : <pre>{txt(item?.preview)}</pre>}</details>
        <button type="button" disabled={blocked} aria-label={`Remove attachment ${txt(item?.name) || id}`} onClick={() => { onEdit(); void attachments.remove(id); }}>Remove</button></li>;
    })}</ul>}
    {workspaceOpen && <fieldset className="workspace-attachment-picker" onKeyDown={(event) => { if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); close(); } }}>
      <legend>Choose a workspace file</legend>
      <label>Workspace folder<input ref={folderInput} aria-label="Attachment workspace folder" value={folderDraft} maxLength={500} onChange={(event) => setFolderDraft(event.target.value)} /></label>
      <button type="button" disabled={blocked || loading} onClick={() => setFolder(folderDraft)}>Open folder</button>
      <button type="button" onClick={close}>Close file picker</button>
      {folder && <button type="button" disabled={blocked} onClick={() => { setFolder(""); setFolderDraft(""); }}>Workspace root</button>}
      {loading && <p role="status">Loading files...</p>}
      {error && <p role="alert">{error}</p>}
      {!loading && <ul>{entries.filter((entry) => entry.directory === true || supported.test(txt(entry.name))).map((entry) => <li key={txt(entry.path)}>
        <button type="button" disabled={blocked} onClick={() => {
          if (entry.directory) { setFolder(txt(entry.path)); setFolderDraft(txt(entry.path)); }
          else { onEdit(); void attachments.add(txt(entry.path)); }
        }}>{entry.directory ? "Open folder " : "Attach "}{txt(entry.name)}</button>
      </li>)}</ul>}
      {!loading && !entries.some((entry) => entry.directory === true || supported.test(txt(entry.name))) && <p>No supported files in this folder.</p>}
    </fieldset>}
  </div>;
}
