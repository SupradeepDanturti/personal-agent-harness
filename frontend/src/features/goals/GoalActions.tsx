import { useContext, useState } from "react";
import { Button, TextInput } from "../../components/controls";
import { type Api } from "../../api/client";
import { type Navigate } from "../../app/navigation";
import { DraftContext } from "../../lib/drafts";
import { txt } from "../../lib/format";
import { useAction } from "../../hooks/useAction";
import { Area, Feedback } from "../../components/ui";

export function GoalActions({ item, api, reload, navigate }: { item: Record<string, unknown>; api: Api; reload: () => Promise<void>; navigate: Navigate }) {
  const store = useContext(DraftContext);
  const action = useAction(reload);
  const [mode, setMode] = useState("");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [notice, setNotice] = useState("");
  const source = txt(item.sourceSessionId);
  const discuss = () => {
    const session = source || "legacy";
    if (store?.read(`chat:${session}`)?.length) { setNotice("Your unsent chat draft is preserved. Send or discard it before preparing a goal discussion."); return; }
    store?.write(`chat:${session}`, `Discuss goal ${txt(item.id)}: ${txt(item.title)}\n${txt(item.description)}\nReview its current state before changing it.`);
    navigate("Chat", session);
  };
  const save = () => void action.run(async () => {
    if (mode === "child") await api("/goals", { title, description, parentId: item.id });
    else await api(`/goals/${encodeURIComponent(txt(item.id))}`, { title, description, expectedRevision: item.revision }, "PATCH");
    setMode("");
  });
  return <>
    <p>{item.creator === "assistant" ? "Created by your assistant" : item.creator === "owner" ? "Created by you" : "Earlier goal"}        - Revision {txt(item.revision)}{item.parentId ? `        - Subgoal of ${txt(item.parentId)}` : ""}</p>
    {source ? <Button label="Open goal source" onClick={() => navigate("Chat", source)} /> : <p>Source conversation unavailable.</p>}
    <div className="button-row">
      <Button label="Discuss goal" onClick={discuss} />
      <Button label="Rename goal" onClick={() => { setMode("rename"); setTitle(txt(item.title)); setDescription(txt(item.description)); }} />
      <Button label="Add subgoal" onClick={() => { setMode("child"); setTitle(""); setDescription(""); }} />
    </div>
    <Feedback error={action.error} notice={notice} />
    {mode && <form className="stack-form" onSubmit={event => { event.preventDefault(); save(); }}>
      <TextInput label={mode === "child" ? "Subgoal title" : "Updated goal title"} value={title} onChange={setTitle} />
      <Area label="Goal description" value={description} onChange={setDescription} />
      <Button label="Save goal changes" onClick={save} isDisabled={action.busy || !title.trim()} />
      <Button label="Cancel goal changes" onClick={() => setMode("")} />
    </form>}
  </>;
}
