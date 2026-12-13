import { createContext, useContext, useEffect, useRef, useState } from "react";
import { views, type Navigate } from "../../app/navigation";
import "./composer.css";

export const ChatActions = createContext<{ settings: () => void; navigate: Navigate } | null>(null);

type Props = {
  focus: () => void;
  findChat: () => void;
  findMessage: () => void;
  disabled: boolean;
};

export function Commands({ focus, findChat, findMessage, disabled }: Props) {
  const shell = useContext(ChatActions);
  const dialog = useRef<HTMLDialogElement>(null);
  const [filter, setFilter] = useState("");
  const [index, setIndex] = useState(0);
  function open() {
    setFilter("");
    setIndex(0);
    dialog.current?.showModal();
    dialog.current?.querySelector("input")?.focus();
  }
  const actions = [
    { title: "Focus composer", key: "M", run: focus },
    { title: "Find a chat", key: "J", run: findChat },
    { title: "Search in this chat", key: "F", run: findMessage },
    { title: "Open settings", key: "S", run: () => shell?.settings() },
    ...views.filter(view => view !== "Chat").map(view => ({ title: "Go to " + view, key: "", run: () => shell?.navigate(view) })),
  ];
  const matches = actions.filter(action => action.title.toLowerCase().includes(filter.trim().toLowerCase()));
  const choose = (action: typeof actions[number]) => {
    dialog.current?.close();
    action.run();
  };
  useEffect(() => {
    const handle = (event: KeyboardEvent) => {
      if (disabled || event.isComposing || event.defaultPrevented || event.repeat ||
          document.querySelector("dialog:modal, [aria-modal=true]")) return;
      const target = event.target;
      if (!(target instanceof HTMLElement) || target.closest("dialog") || event.ctrlKey || event.metaKey) return;
      const editing = target.isContentEditable || target.matches("input, textarea, select");
      if (event.key === "/" && !event.shiftKey && (event.altKey || !editing)) {
        event.preventDefault();
        open();
      } else if (event.altKey && event.shiftKey) {
        const action = actions.find(item => item.key === event.key.toUpperCase());
        if (!action) return;
        event.preventDefault();
        action.run();
      }
    };
    window.addEventListener("keydown", handle);
    return () => window.removeEventListener("keydown", handle);
  });
  return <>
    <button type="button" className="composer-tool" aria-label="Commands and keyboard shortcuts" title="Commands and keyboard shortcuts (Alt + /)" disabled={disabled} onClick={open}>/</button>
    <dialog ref={dialog} className="chat-commands" aria-label="Commands and keyboard shortcuts">
      <header><strong>Commands and keyboard shortcuts</strong><button type="button" aria-label="Close commands" onClick={() => dialog.current?.close()}>×</button></header>
      <p>Alt + / opens commands. Type / in your message for a literal slash.</p>
      <input role="combobox" aria-expanded="true" aria-controls="chat-actions" aria-label="Filter commands" aria-activedescendant={matches.length ? "action-" + index : undefined}
        value={filter} onChange={event => { setFilter(event.target.value); setIndex(0); }}
        onKeyDown={event => {
          if (event.nativeEvent.isComposing) return;
          if (event.key === "Enter") {
            event.preventDefault();
            if (matches[index]) choose(matches[index]);
          } else if (matches.length && ["ArrowDown", "ArrowUp"].includes(event.key)) {
            event.preventDefault();
            const next = (index + (event.key === "ArrowDown" ? 1 : -1) + matches.length) % matches.length;
            setIndex(next);
            document.getElementById("action-" + next)?.scrollIntoView({ block: "nearest" });
          }
        }} />
      <div role="listbox" id="chat-actions" aria-label="Chat actions">
        {matches.map((action, i) => <button type="button" role="option" key={action.title} id={"action-" + i} tabIndex={-1} aria-selected={index === i} onClick={() => choose(action)}>
          {action.title}{action.key && <kbd>Alt + Shift + {action.key}</kbd>}
        </button>)}
      </div>
      {!matches.length && <p role="status">No matching commands</p>}
    </dialog>
  </>;
}
