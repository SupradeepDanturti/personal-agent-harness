import { Icon } from "../../components/Icon";
import { useEffect, useLayoutEffect, useId, useRef, useState } from "react";
import type { Api, Item } from "../../api/client";
import { list, txt } from "../../lib/format";
import "./message-reactions.css";

import choices from "../../../../backend/src/harness/persistence/reaction_catalog.json";

const categories = [...new Set(choices.map(choice => choice.category))];
const quickChoices = choices.filter(choice => choice.quick);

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
  const picker = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState({ left: 0, top: 0 });
  const moreTrigger = useRef<HTMLButtonElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("All");
  const [open, setOpen] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const reactions = list(message, "reactions");
  const owner = choices.find((choice) => reactions.some((entry) => entry.actor === "user" && entry.reaction === choice.name));
  const assistant = choices.find((choice) => reactions.some((entry) => entry.actor === "assistant" && entry.reaction === choice.name));

  useLayoutEffect(() => {
    if (!open) return;
    const place = () => {
      const anchor = trigger.current?.getBoundingClientRect();
      const bounds = picker.current?.getBoundingClientRect();
      if (!anchor || !bounds) return;
      const left = Math.max(8, Math.min(anchor.left, window.innerWidth - bounds.width - 8));
      const top = Math.max(8, anchor.top > bounds.height + 8 ? anchor.top - bounds.height - 8 : Math.min(anchor.bottom + 8, window.innerHeight - bounds.height - 8));
      setPosition({ left, top });
    };
    place();
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);
    return () => { window.removeEventListener("resize", place); window.removeEventListener("scroll", place, true); };
  }, [open, expanded, query, category]);

  useEffect(() => {
    if (!open) { setExpanded(false); setQuery(""); setCategory("All"); return; }
    if (expanded) search.current?.focus();
    else if (document.activeElement === trigger.current) container.current?.querySelector<HTMLButtonElement>("[data-reaction-choice]")?.focus();
  }, [open, expanded]);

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
    setExpanded(false);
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
      if (!open) return;
      if (event.key === "Escape") {
        event.preventDefault(); event.stopPropagation();
        if (expanded) { setExpanded(false); moreTrigger.current?.focus(); }
        else { setOpen(false); trigger.current?.focus(); }
      } else if (["ArrowRight", "ArrowLeft", "ArrowDown", "ArrowUp", "Home", "End"].includes(event.key) && event.target instanceof HTMLButtonElement && event.target.hasAttribute("data-reaction-choice")) {
        const buttons = [...event.currentTarget.querySelectorAll<HTMLButtonElement>("[data-reaction-choice]")];
        const current = buttons.indexOf(event.target);
        const next = event.key === "Home" ? 0 : event.key === "End" ? buttons.length - 1 : (current + (["ArrowLeft", "ArrowUp"].includes(event.key) ? -1 : 1) + buttons.length) % buttons.length;
        event.preventDefault(); buttons[next]?.focus();
      }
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
        {owner ? <span aria-hidden="true">{owner.emoji}</span> : <Icon name="smile" size={15}/>}React
      </button>
      {open && !readOnly && <div id={id} ref={picker} style={{ position: "fixed", ...position, right: "auto", bottom: "auto" }} className={`message-reaction-picker${expanded ? " expanded" : ""}`} role="group" aria-label="Choose a reaction">
        {!expanded && quickChoices.map((choice) => <button type="button" key={choice.name} data-reaction-choice aria-label={choice.label}
          aria-pressed={choice.name === owner?.name} title={choice.name === owner?.name ? `Remove ${choice.label}` : choice.label}
          onClick={() => void choose(choice)}><span aria-hidden="true">{choice.emoji}</span></button>)}
        <button className="reaction-more" type="button" ref={moreTrigger} aria-expanded={expanded}
          onClick={() => { if (expanded) { setExpanded(false); moreTrigger.current?.focus(); } else setExpanded(true); }}>{expanded ? "Back to quick reactions" : "More reactions"}</button>
        {expanded && <div className="reaction-browser">
          <label>Search reactions<input ref={search} value={query} onChange={event => setQuery(event.target.value)} /></label>
          <label>Reaction category<select aria-label="Reaction category" value={category} onChange={event => setCategory(event.target.value)}><option>All</option>{categories.map(name => <option key={name}>{name}</option>)}</select></label>
          <div className="reaction-browser-choices" role="group" aria-label="More reaction choices">{choices.filter(choice => (category === "All" || choice.category === category) && `${choice.label} ${choice.name}`.toLowerCase().includes(query.toLowerCase())).map(choice => <button type="button" key={choice.name} data-reaction-choice aria-label={choice.label} title={choice.label} aria-pressed={choice.name === owner?.name} onClick={() => void choose(choice)}><span aria-hidden="true">{choice.emoji}</span></button>)}</div>
          {!choices.some(choice => (category === "All" || choice.category === category) && `${choice.label} ${choice.name}`.toLowerCase().includes(query.toLowerCase())) && <p role="status">No matching reactions.</p>}
        </div>}
      </div>}
      {error && <span className="message-reaction-error" role="status">{error}</span>}
    </div>
  );
}
