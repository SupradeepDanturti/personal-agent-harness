import { useEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { Api } from "../../api/client";
import { readDestination, type Navigate } from "../../app/navigation";
import { useDraft } from "../../lib/drafts";
import { txt } from "../../lib/format";

function staticHtml(source: string) {
  const template = document.createElement("template");
  template.innerHTML = source;
  template.content.querySelectorAll("script,link,base,meta,object,iframe,embed,frame,template,noscript,svg,math").forEach(node => node.remove());
  for (const node of template.content.querySelectorAll("*")) {
    for (const attr of node.getAttributeNames()) {
      if (attr === "src" && !/^data:image\/(?:png|jpeg|gif|webp);base64,/i.test(node.getAttribute(attr) ?? "")) node.removeAttribute(attr);
      if (/^(on|href$|action$|formaction$|target$|srcset$|autofocus$|ping$|contenteditable$|download$)/i.test(attr)) node.removeAttribute(attr);
    }
  }
  return `<!doctype html><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'"><style>body{font:16px/1.55 system-ui;margin:24px;overflow-wrap:anywhere}img{max-width:100%}</style>${template.innerHTML}`;
}

export function ArtifactEditor({ api, path, initial, sha, close, navigate }: {
  api: Api; path: string; initial: string; sha: string; close: () => void; navigate: Navigate;
}) {
  const { view, id } = readDestination();
  const chat = view === "Chat" && id ? id : "legacy";
  const draft = useDraft("chat:" + chat);
  const request = useDraft("chat-request:" + chat);
  const edits = useDraft("artifact:edits:" + path);
  const revision = useDraft("artifact:base:" + path);
  const [saved, setSaved] = useState({ content: initial, sha });
  const [editing, setEditing] = useState(false);
  const [selection, setSelection] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const article = useRef<HTMLElement>(null);
  const content = edits.value ?? saved.content;
  const html = /\.html$/i.test(path);
  const preview = useMemo(() => html && !editing ? staticHtml(content) : "", [content, editing, html]);

  useEffect(() => {
    function selected() {
      const range = document.getSelection();
      if (range && article.current?.contains(range.anchorNode) && article.current.contains(range.focusNode))
        setSelection(range.toString().trim());
    }
    document.addEventListener("selectionchange", selected);
    return () => document.removeEventListener("selectionchange", selected);
  }, []);

  function clear() {
    edits.write();
    revision.write();
    setError("");
    setSelection("");
  }
  async function save() {
    setBusy(true);
    setError("");
    try {
      const data = await api("/files", { path, content, expectedSha256: revision.value ?? saved.sha });
      setSaved({ content, sha: txt(data.sha256) });
      window.dispatchEvent(new CustomEvent("artifact-saved", { detail: { path, content } }));
      clear();
      setEditing(false);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Save failed. Your draft is preserved.");
    } finally { setBusy(false); }
  }

  function quote() {
    const excerpt = [path, ...selection.split("\n")].map(line => "> " + line).join("\n");
    const next = excerpt + "\n\n" + (draft.value ?? "");
    if (next.length > 12000) {
      setError("Select a shorter passage to fit your message.");
      return;
    }
    if (request.value) {
      setError("Finish sending the current draft before adding a selection.");
      return;
    }
    flushSync(() => {
      draft.write(next);
      setSelection("");
      setError("");
      if (view !== "Chat" || matchMedia("(max-width: 1120px)").matches) close();
    });
    if (view !== "Chat") navigate("Chat");
    else {
      const field = document.querySelector<HTMLTextAreaElement>("#message");
      field?.focus();
      field?.setSelectionRange(next.length, next.length);
    }
  }
  return <>
    <div className="artifact-tools">
      <button type="button" onClick={() => { setSelection(""); setEditing(!editing); }}>{editing ? "Preview" : "Edit"}</button>
      {edits.value !== undefined && <>
        <button type="button" disabled={busy} onClick={() => void save()}>{busy ? "Saving…" : "Save changes"}</button>
        <button type="button" disabled={busy} onClick={clear}>Discard edits</button>
      </>}
      {selection ? <button type="button" className="artifact-quote" onClick={quote}>
        {view === "Chat" ? "Ask agent about selection" : "Quote in main chat"}
      </button> : <small>Select text to ask the agent</small>}
      {(error || edits.warning) && <span role="alert">{error || edits.warning}</span>}
    </div>
    {editing ? <textarea className="artifact-source" aria-label="Artifact source" value={content} disabled={busy}
      onSelect={e => setSelection(e.currentTarget.value.slice(e.currentTarget.selectionStart, e.currentTarget.selectionEnd).trim())}
      onChange={e => {
        setSelection("");
        if (revision.value === undefined) revision.write(saved.sha);
        edits.write(e.target.value);
      }} /> : html ?
      <iframe className="artifact-html" sandbox="allow-same-origin" referrerPolicy="no-referrer" title="HTML artifact preview" srcDoc={preview}
        onLoad={event => {
          const doc = event.currentTarget.contentDocument;
          if (doc) {
            doc.onselectionchange = () => setSelection(doc.getSelection()?.toString().trim() ?? "");
            doc.onkeydown = e => { if (e.key === "Escape") close(); };
          }
        }} /> :
      <article ref={article} tabIndex={0}>
        <Markdown remarkPlugins={[remarkGfm]} skipHtml components={{
          img: ({ alt }) => alt || null,
          a: ({ href, children }) => href && /^https?:\/\//i.test(href) ? <a href={href} rel="noopener noreferrer" target="_blank">{children}</a> : <>{children}</>,
        }}>{content}</Markdown>
      </article>}
  </>;
}
