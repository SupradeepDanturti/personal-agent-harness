import "./discovery.css";
import { useState } from "react";
import type { Api, Item } from "../../api/client";
import { list, txt } from "../../lib/format";
import { useResource } from "../../hooks/useResource";
import { Button } from "../../components/controls";
import { Feedback } from "../../components/ui";

export function ReadableExport({ api }: { api: Api }) {
  const [open, setOpen] = useState(false);
  return <section><h4>Export your work</h4><p>Choose conversations, goals and saved documents for a readable local copy.</p><Button label="Choose export records" variant="secondary" onClick={() => setOpen(true)} />{open && <ExportSelection api={api} close={() => setOpen(false)} />}</section>;
}

function ExportSelection({ api, close }: { api: Api; close: () => void }) {
  const resource = useResource(api, "/export/catalog");
  const [selected, setSelected] = useState<string[]>([]);
  const [preview, setPreview] = useState<Item | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const selection = selected.map(key => { const [kind, id] = JSON.parse(key) as string[]; return { kind, id }; });
  const run = async (action: () => Promise<void>) => {
    setBusy(true); setError("");
    try { await action(); } catch (cause) { setPreview(null); setError(cause instanceof Error ? cause.message : String(cause)); }
    finally { setBusy(false); }
  };
  return <div className="stack-form export-selection" aria-label="Export selection">
    <Feedback loading={resource.loading} error={resource.error || error} />
    <fieldset disabled={busy}><legend>Select retained work</legend>
      {list(resource.data, "items").map(item => { const key = JSON.stringify([item.kind, item.id]); return <label className="native-field" key={key}><span><input type="checkbox" disabled={Boolean(item.unavailable)} checked={selected.includes(key)} onChange={event => { setPreview(null); setSelected(event.target.checked ? [...selected, key] : selected.filter(value => value !== key)); }} /> {txt(item.kind)}: {txt(item.label)}{item.unavailable ? " (needs review)" : ""}</span></label>; })}
    </fieldset>
    {!resource.loading && !list(resource.data, "items").length && <p>No retained work is available to export.</p>}
    <div className="button-row"><Button label="Preview export" variant="secondary" isDisabled={busy || !selected.length} onClick={() => void run(async () => setPreview(await api("/export/preview", { selection })))} /><Button label="Cancel export" variant="ghost" isDisabled={busy} onClick={close} /></div>
    {preview && <section aria-label="Export preview"><p>{txt(preview.notice)}</p><ul>{list(preview, "records").map(item => <li key={`${txt(item.kind)}:${txt(item.id)}`}>{txt(item.kind)}: {txt(item.label)}{item.kind === "conversation" ? ` · ${Number(item.messageCount)} retained messages` : ""}</li>)}</ul>
      <p>The ZIP includes readable Markdown, JSON records and a versioned manifest. The source is checked again before download.</p>
      <Button label="Download selected work" variant="primary" isDisabled={busy} onClick={() => void run(async () => {
        const result = await api("/export/download", { selection, digest: preview.digest });
        const bytes = Uint8Array.from(atob(txt(result.base64)), character => character.charCodeAt(0));
        const url = URL.createObjectURL(new Blob([bytes], { type: "application/zip" }));
        const anchor = document.createElement("a"); anchor.href = url; anchor.download = txt(result.filename); anchor.click();
        window.setTimeout(() => URL.revokeObjectURL(url), 1000); close();
      })} />
    </section>}
  </div>;
}
