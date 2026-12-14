import { useState } from "react";
import type { Api } from "../api/client";
import { list, txt } from "../lib/format";
import { useResource } from "../hooks/useResource";

export function modelName(id: unknown) {
  return txt(id).replace(/^litellm:(account\/)?/, "");
}

export function useJobModel(api: Api) {
  const { data, error, loading } = useResource(api, "/models");
  const [choice, setChoice] = useState("");
  const modelId = choice || txt(data.defaultModelId);
  const options = list(data, "models");
  const active = options.find(item => item.id === modelId);
  const blocked = loading || !active?.configured;
  const picker = <label className="job-model">Model for this run
    <select value={modelId} disabled={loading} onChange={event => setChoice(event.target.value)}>
      {!active && <option value={modelId} disabled>{loading ? "Loading models…" : "Select an available model"}</option>}
      {options.map(item => <option key={txt(item.id)} value={txt(item.id)} disabled={!item.configured}>
        {txt(item.label)} · {txt(item.provider)}
      </option>)}
    </select>
    {error && <span role="alert">{error}</span>}
    {!loading && blocked && <a href="/#/chat?connect=models">Connect models</a>}
  </label>;
  return { modelId, picker, blocked };
}
