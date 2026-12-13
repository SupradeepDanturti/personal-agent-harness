import { useEffect, useRef, useState } from "react";
import type { Api, Item } from "../../api/client";
import { obj, txt } from "../../lib/format";

export function ModelAccounts({ api, onRefresh, onClose }: { api: Api; onRefresh: () => void; onClose: () => void }) {
  const [accounts, setAccounts] = useState<Item | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [key, setKey] = useState("");
  const [copied, setCopied] = useState(false);
  const [model, setModel] = useState("gpt-6.1-sol");
  const generation = useRef(0);
  const alive = useRef(true);
  const chatgpt = obj(accounts?.chatgpt);
  const opencode = obj(accounts?.opencode);
  const pending = chatgpt.pending === true;
  const available = accounts?.available === true;

  useEffect(() => {
    alive.current = true;
    api("/model-accounts").then(value => { if (alive.current) setAccounts(value); }).catch(() => { if (alive.current) setError("Could not load model connections. Close and reopen to retry."); });
    return () => { alive.current = false; };
  }, [api]);

  useEffect(() => {
    if (!pending || busy) return;
    const timer = window.setInterval(() => {
      const version = generation.current;
      api("/model-accounts").then(value => {
        if (!alive.current || version !== generation.current) return;
        setAccounts(value);
        setError("");
        if (obj(value.chatgpt).pending !== true) onRefresh();
      }).catch(() => { if (alive.current) setError("Connection status is unavailable. Retrying…"); });
    }, 2000);
    return () => window.clearInterval(timer);
  }, [api, pending, busy, onRefresh]);

  async function update(provider: string, body: Item) {
    generation.current += 1;
    setBusy(true);
    setError("");
    setCopied(false);
    try {
      const value = await api(`/model-accounts/${provider}`, body);
      if (alive.current) setAccounts(value);
      onRefresh();
    } catch {
      if (alive.current) setError("Could not update this connection. Please try again.");
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  return <>
    <header className="model-accounts-heading"><div><span className="model-accounts-eyebrow">YOUR MODEL ACCOUNTS</span><h3>Connect models</h3></div><button type="button" aria-label="Close model connections" onClick={onClose}>×</button></header>
    <p>Choose how your assistant connects. The selected provider receives your messages, conversation context and tool results.</p>
    {!accounts && !error && <p role="status">Loading connections…</p>}
    {accounts && !available && <p role="status">Model connections are unavailable on this server.</p>}
    <section className="model-account-card" aria-label="ChatGPT connection">
      <div className="model-account-title"><h4>ChatGPT</h4><span>{chatgpt.connected === true ? "Connected" : pending ? "Waiting for sign-in" : "Subscription"}</span></div>
      <p>Use your ChatGPT subscription with GPT-6.1 Sol. Sign in securely in your browser.</p>
      {pending ? <div className="model-device-flow"><p>Enter this code on the OpenAI sign-in page:</p><output aria-label="ChatGPT device code">{txt(chatgpt.code) || "Preparing code…"}</output><div className="model-account-actions"><button type="button" disabled={!chatgpt.code} onClick={() => { navigator.clipboard.writeText(txt(chatgpt.code)).then(() => setCopied(true)).catch(() => setError("Copy was unavailable. Select and copy the code above.")); }}>{copied ? "Copied" : "Copy code"}</button>{chatgpt.url === "https://auth.openai.com/codex/device" && <a href="https://auth.openai.com/codex/device" target="_blank" rel="noopener noreferrer">Open OpenAI sign-in ↗</a>}</div><p role="status">Waiting for you to finish signing in…</p><button type="button" disabled={busy} onClick={() => void update("chatgpt", { action: "cancel" })}>Cancel sign-in</button></div> : <button type="button" disabled={!available || busy} onClick={() => void update("chatgpt", chatgpt.connected === true ? { action: "disconnect" } : { action: "connect", model: model.trim() || "gpt-6.1-sol" })}>{chatgpt.connected === true ? "Disconnect ChatGPT" : "Sign in with ChatGPT"}</button>}
      {!pending && chatgpt.connected !== true && <details className="model-custom-choice"><summary>Model options</summary><label htmlFor="chatgpt-model">Codex model</label><input id="chatgpt-model" value={model} disabled={busy} onChange={event => setModel(event.target.value)} /></details>}
      {Boolean(chatgpt.error) && <p role="alert">{txt(chatgpt.error)}</p>}
    </section>
    <section className="model-account-card" aria-label="OpenCode connection">
      <div className="model-account-title"><h4>OpenCode</h4><span>{opencode.connected === true ? `Connected · ${Number(opencode.count) || 0} models` : "Personal API key"}</span></div>
      <p>Create a personal API key in the <a href="https://opencode.ai/auth" target="_blank" rel="noopener noreferrer">OpenCode Console ↗</a>. Usage may cost credits.</p>
      {opencode.connected === true ? <button type="button" disabled={!available || busy} onClick={() => void update("opencode", { action: "disconnect" })}>Disconnect OpenCode</button> : <form className="model-key-form" onSubmit={event => { event.preventDefault(); const submittedKey = key.trim(); setKey(""); void update("opencode", { action: "connect", key: submittedKey }); }}><label htmlFor="opencode-personal-key">Personal API key</label><input id="opencode-personal-key" type="password" autoComplete="off" spellCheck={false} value={key} disabled={!available || busy} onChange={event => setKey(event.target.value)} placeholder="Paste your Console key" /><button type="submit" disabled={!available || busy || !key.trim()}>Connect OpenCode</button></form>}
      <p className="model-account-note">Stored securely on your server. Never added to chat or browser storage.</p>
    </section>
    {error && <p role="alert">{error}</p>}
    <footer className="model-account-actions"><button type="button" onClick={onClose}>Close</button><button type="button" onClick={() => { onRefresh(); onClose(); }}>Refresh models</button></footer>
  </>;
}


