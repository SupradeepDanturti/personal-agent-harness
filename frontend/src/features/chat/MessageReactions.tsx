import { useEffect, useId, useRef, useState } from "react";
import type { Api, Item } from "../../api/client";
import { list, txt } from "../../lib/format";
import "./message-reactions.css";

const choices = [
  { name: "thumbs_up", label: "Thumbs up", emoji: "👍" },
  { name: "heart", label: "Heart", emoji: "❤️" },
  { name: "laugh", label: "Laugh", emoji: "😂" },
  { name: "surprised", label: "Surprised", emoji: "😮" },
  { name: "sad", label: "Sad", emoji: "😢" },
  { name: "celebrate", label: "Celebrate", emoji: "🎉" },
] as const;

type Choice = (typeof choices)[number];

export function MessageReactions({ api, sessionId, message, onChange, readOnly = false }: {
  api: Api;
  sessionId: string;
  message: Item;
  readOnly?: boolean;
  onChange: (reactions: Item[]) => void;
}) {
  const id = useId();
  const container = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const saving = useRef(false);
  const [open, setOpen] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const reactions = list(message, "reactions");
  const owner = choices.find((choice) => reactions.some((entry) => entry.actor === "user" && entry.reaction === choice.name));
  const assistant = choices.find((choice) => reactions.some((entry) => entry.actor === "assistant" && entry.reaction === choice.name));

  useEffect(() => {
    if (!open) return;
    const closeOutside = (event: PointerEvent) => {
      if (event.target instanceof Node && !container.current?.contains(event.target)) setOpen(false);
    };
    document.addEventListener("pointerdown", closeOutside);
    return () => document.removeEventListener("pointerdown", closeOutside);
  }, [open]);

  const choose = async (choice: Choice) => {
    if (saving.current || readOnly) return;
    saving.current = true;
    setPending(true);
    setOpen(false);
    setError("");
    trigger.current?.focus();
    try {
      const path = `/chat-sessions/${encodeURIComponent(sessionId)}/messages/${encodeURIComponent(txt(message.id))}/reaction`;
      const result = await api(path, { reaction: choice.name === owner?.name ? null : choice.name });
      onChange(list(result, "reactions"));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Couldn't save the reaction.");
    } finally {
      saving.current = false;
      setPending(false);
    }
  };

  return (
    <div className="message-reactions" ref={container} onBlur={(event) => {
      if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false);
    }} onKeyDown={(event) => {
      if (!open || event.key !== "Escape") return;
      event.stopPropagation();
      setOpen(false);
      trigger.current?.focus();
    }}>
      {assistant && <span className="message-reaction-chip" role="img"
        aria-label={`Assistant reacted with ${assistant.label}`} title={`Assistant reacted with ${assistant.label}`}>
        <span aria-hidden="true">{assistant.emoji}</span>
      </span>}
      <button type="button" className={`message-reaction-trigger${owner ? " has-reaction" : ""}`} ref={trigger}
        aria-label={owner ? `Change reaction, currently ${owner.label}` : "Add reaction"}
        title={owner ? `You reacted with ${owner.label}` : "Add reaction"}
        aria-controls={open ? id : undefined} aria-expanded={open} aria-disabled={pending || readOnly} disabled={readOnly}
        onClick={() => { if (!pending && !readOnly) setOpen((value) => !value); }}>
        <span aria-hidden="true">{owner?.emoji ?? "☺"}</span>
      </button>
      {open && !readOnly && <div id={id} className="message-reaction-picker" role="group" aria-label="Choose a reaction">
        {choices.map((choice) => <button type="button" key={choice.name} aria-label={choice.label}
          aria-pressed={choice.name === owner?.name} title={choice.name === owner?.name ? `Remove ${choice.label}` : choice.label}
          onClick={() => void choose(choice)}><span aria-hidden="true">{choice.emoji}</span></button>)}
      </div>}
      {error && <span className="message-reaction-error" role="status">{error}</span>}
    </div>
  );
}
