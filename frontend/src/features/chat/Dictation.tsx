import { useLayoutEffect, useRef, useState, type RefObject } from "react";

type Recognizer = {
  start(): void;
  stop(): void;
  abort(): void;
  lang: string;
  onresult: (event: { results: ArrayLike<{ 0: { transcript: string } }> }) => void;
  onerror: (event: { error: string }) => void;
  onend: () => void;
};
type Speech = new () => Recognizer;
type Props = { composer: RefObject<HTMLTextAreaElement | null>; edit: (text: string) => void; disabled: boolean };

export function Dictation({ composer, edit, disabled }: Props) {
  const browser = window as Window & { SpeechRecognition?: Speech; webkitSpeechRecognition?: Speech };
  const SpeechInput = browser.SpeechRecognition ?? browser.webkitSpeechRecognition;
  const active = useRef<Recognizer | null>(null);
  const [phase, setPhase] = useState<"idle" | "ready" | "listening" | "stopping" | "review">("idle");
  const [text, setText] = useState("");
  const [error, setError] = useState("");

  function abort() {
    const old = active.current;
    active.current = null;
    old?.abort();
  }
  function clear() {
    abort();
    setPhase("idle");
    setText("");
    setError("");
  }
  useLayoutEffect(() => {
    if (disabled) clear();
    return abort;
  }, [disabled]);

  function start() {
    if (!SpeechInput || active.current) return;
    setError("");
    setText("");
    try {
      const source = new SpeechInput();
      active.current = source;
      source.lang = navigator.language;
      let transcript = "";
      source.onresult = (event) => {
        if (active.current !== source) return;
        transcript = Array.from(event.results, result => result[0].transcript).join(" ").trim();
        setText(transcript);
      };
      source.onerror = ({ error }) => {
        if (active.current !== source) return;
        active.current = null;
        setPhase("ready");
        setError(error === "not-allowed" || error === "service-not-allowed"
          ? "Microphone or speech service permission denied."
          : "Could not transcribe audio. Check your microphone and browser speech service.");
      };
      source.onend = () => {
        if (active.current !== source) return;
        active.current = null;
        setPhase(transcript ? "review" : "ready");
        if (!transcript) setError("No speech detected.");
      };
      setPhase("listening");
      source.start();
    } catch {
      clear();
      setError("Could not start speech recognition in this browser.");
      setPhase("ready");
    }
  }

  function insert() {
    const field = composer.current;
    if (!field || field.disabled || !text.trim()) return;
    const start = field.selectionStart;
    const next = field.value.slice(0, start) + text + field.value.slice(field.selectionEnd);
    if (next.length > field.maxLength) {
      setError("Shorten the transcript or the draft to fit the message limit.");
      return;
    }
    edit(next);
    clear();
    field.focus();
    requestAnimationFrame(() => field.setSelectionRange(start + text.length, start + text.length));
  }

  if (phase === "idle") return <button type="button" className="composer-tool" aria-label="Dictate a message" title="Dictate a message" disabled={disabled} onClick={() => setPhase("ready")}>
    <svg width="18" height="18" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="1.7" fill="none" aria-hidden="true"><rect x="9" y="2" width="6" height="13" rx="3"/><path d="M5 10a7 7 0 0 0 14 0M12 17v5M8 22h8"/></svg>
  </button>;
  return <div className="speech-panel" role="group" aria-label="Dictation">
    {phase === "ready" && (SpeechInput ? <>
      <p>Your browser may send audio to its speech service. Harness only inserts the text you review.</p>
      <button type="button" onClick={start}>Start dictation</button>
    </> : <p role="status">Speech recognition is unavailable in this browser. You can still type.</p>)}
    {(phase === "listening" || phase === "stopping") && <>
      <span role="status">{phase === "listening" ? "Listening…" : "Finishing…"}</span>
      <button type="button" disabled={phase === "stopping"} onClick={() => { setPhase("stopping"); active.current?.stop(); }}>Stop dictation</button>
    </>}
    {phase === "review" && <>
      <textarea aria-label="Review transcript" rows={2} value={text} onChange={event => setText(event.target.value)} />
      <button type="button" disabled={!text.trim()} onClick={insert}>Insert transcript</button>
    </>}
    <button type="button" onClick={() => { clear(); composer.current?.focus(); }}>Cancel dictation</button>
    {error && <p role="alert">{error}</p>}
  </div>;
}
