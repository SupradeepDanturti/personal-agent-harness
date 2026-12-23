import { useEffect, useState } from "react";
import { type Api, type Item } from "../../api/client";
import type { Navigate } from "../../app/navigation";
import { Button } from "../../components/controls";
import { useJobModel } from "../../components/JobModel";
import { Area, Card, Empty, Feedback, Refresh } from "../../components/ui";
import { useAction } from "../../hooks/useAction";
import { useResource } from "../../hooks/useResource";
import { list, obj, txt } from "../../lib/format";

const categories = [
  { id: "all", label: "All" },
  { id: "daily", label: "Daily" },
  { id: "research", label: "Research" },
  { id: "communication", label: "Communication" },
  { id: "finance", label: "Finance" },
  { id: "automation", label: "Automation" },
] as const;

type LaunchReceipt = {
  playbookId: string;
  kind: string;
  resourceId: string;
  name: string;
};

export function Playbooks({ api, navigate }: { api: Api; navigate: Navigate }) {
  const resource = useResource(api, "/playbooks");
  const action = useAction();
  const job = useJobModel(api);
  const [category, setCategory] = useState<string>("all");
  const [selectedId, setSelectedId] = useState("");
  const [prompts, setPrompts] = useState<Record<string, string>>({});
  const [intervals, setIntervals] = useState<Record<string, string>>({});
  const [receipt, setReceipt] = useState<LaunchReceipt | null>(null);

  const allPlaybooks = list(resource.data, "playbooks");
  const visible =
    category === "all"
      ? allPlaybooks
      : allPlaybooks.filter((item) => txt(item.category) === category);

  useEffect(() => {
    if (!visible.length) return;
    if (!visible.some((item) => txt(item.id) === selectedId)) {
      setSelectedId(txt(visible[0].id));
    }
  }, [visible, selectedId]);

  const selected =
    visible.find((item) => txt(item.id) === selectedId) || visible[0];
  const selectedKey = selected ? txt(selected.id) : "";
  const scheduleDefaults = selected ? obj(selected.scheduleDefaults) : {};
  const promptValue =
    selectedKey && selectedKey in prompts
      ? prompts[selectedKey]
      : txt(selected?.defaultPrompt);
  const intervalValue =
    selectedKey && selectedKey in intervals
      ? intervals[selectedKey]
      : String(scheduleDefaults.intervalMinutes ?? 360);
  const isSchedule = txt(selected?.kind) === "schedule";
  const parsedInterval = Number(intervalValue);
  const validInterval =
    !isSchedule ||
    (Number.isInteger(parsedInterval) &&
      parsedInterval >= 1 &&
      parsedInterval <= 43200);

  const launch = () => {
    if (!selected || job.blocked) return;
    const id = txt(selected.id);
    const name = txt(selected.name);
    const kind = txt(selected.kind);
    void action.run(async () => {
      const payload: Item = {
        prompt: promptValue.trim(),
        modelId: job.modelId,
      };
      if (kind === "schedule") {
        payload.intervalMinutes = parsedInterval;
      }
      const response = await api(
        `/playbooks/${encodeURIComponent(id)}/launch`,
        payload,
      );
      const created = obj(response.resource);
      setReceipt({
        playbookId: id,
        kind: txt(response.kind) || kind,
        resourceId: txt(created.id),
        name,
      });
    }, `Launched ${name}.`);
  };

  return (
    <>
      <Feedback
        loading={resource.loading}
        error={resource.error || action.error}
        notice={action.notice}
      />
      {receipt && (
        <div className="info-banner playbook-receipt" role="status">
          <span>
            <strong>{receipt.name}</strong> is ready in{" "}
            {receipt.kind === "schedule" ? "Schedules" : "Workflows"}.
          </span>
          <Button
            label={
              receipt.kind === "schedule" ? "Open Schedules" : "Open Workflow"
            }
            variant="secondary"
            onClick={() =>
              receipt.kind === "schedule"
                ? navigate("Schedules")
                : navigate("Workflows", receipt.resourceId)
            }
          />
        </div>
      )}
      <Card
        title="Curated playbooks"
        actions={<Refresh reload={resource.reload} />}
      >
        <div
          className="playbook-filters"
          role="group"
          aria-label="Filter playbooks by category"
        >
          {categories.map((entry) => (
            <button
              key={entry.id}
              type="button"
              className={`playbook-filter ${category === entry.id ? "active" : ""}`}
              aria-pressed={category === entry.id}
              onClick={() => setCategory(entry.id)}
            >
              {entry.label}
            </button>
          ))}
        </div>
        {!visible.length && !resource.loading && (
          <Empty title="No playbooks in this category.">
            Choose another category to browse ready-to-run agent workflows.
          </Empty>
        )}
        <div className="playbook-grid">
          {visible.map((item) => {
            const id = txt(item.id);
            const isSelected = id === selectedKey;
            const tier = txt(item.planTier);
            return (
              <button
                key={id}
                type="button"
                className={`playbook-card ${isSelected ? "selected" : ""}`}
                aria-pressed={isSelected}
                onClick={() => setSelectedId(id)}
              >
                <div className="playbook-card-top">
                  <strong>{txt(item.name)}</strong>
                  <span
                    className={`pill ${tier === "cloud_pro" ? "status-pending" : "status-completed"}`}
                  >
                    {tier === "cloud_pro" ? "Cloud Pro" : "Free"}
                  </span>
                </div>
                <p>{txt(item.summary)}</p>
                <div className="playbook-badges">
                  <span className="pill">{txt(item.safetyBadge)}</span>
                  <span className="pill">
                    {txt(item.kind) === "schedule" ? "Schedule" : "Workflow"}
                  </span>
                </div>
              </button>
            );
          })}
        </div>
      </Card>
      {selected && (
        <Card title={`Configure & launch · ${txt(selected.name)}`}>
          <div className="stack-form">
            <div className="playbook-badges">
              <span className="pill">{txt(selected.safetyBadge)}</span>
              <span className="pill">
                {txt(selected.planTier) === "cloud_pro"
                  ? "Cloud Pro"
                  : "Free"}
              </span>
              <span className="pill">
                {isSchedule
                  ? "Recurring interval monitor"
                  : `${list(selected, "specialists").length} specialists + Verifier + Synthesizer`}
              </span>
            </div>
            <Area
              label="Playbook prompt"
              value={promptValue}
              onChange={(value) =>
                setPrompts((current) => ({ ...current, [selectedKey]: value }))
              }
              maxLength={12000}
              rows={4}
            />
            {isSchedule ? (
              <label className="native-field">
                Check interval (minutes)
                <input
                  type="number"
                  min={1}
                  max={43200}
                  value={intervalValue}
                  onChange={(event) =>
                    setIntervals((current) => ({
                      ...current,
                      [selectedKey]: event.target.value,
                    }))
                  }
                />
              </label>
            ) : (
              <details>
                <summary>
                  Inspect team roles ({list(selected, "specialists").length}{" "}
                  specialists)
                </summary>
                <ul className="goal-steps">
                  {list(selected, "specialists").map((agent, index) => (
                    <li key={index}>
                      <strong>{txt(agent.role)}:</strong> {txt(agent.prompt)}
                    </li>
                  ))}
                  <li>
                    <strong>Verifier:</strong> Checks claims against sources and
                    flags contradictions or uncertainty.
                  </li>
                  <li>
                    <strong>Synthesizer:</strong> Combines specialist and
                    verifier findings into one final brief.
                  </li>
                </ul>
              </details>
            )}
            {job.picker}
            <div className="button-row">
              <Button
                label="Launch playbook"
                variant="primary"
                isDisabled={
                  action.busy ||
                  job.blocked ||
                  !promptValue.trim() ||
                  !validInterval
                }
                onClick={launch}
              />
              <Button
                label="Reset prompt"
                variant="secondary"
                isDisabled={action.busy}
                onClick={() =>
                  setPrompts((current) => ({
                    ...current,
                    [selectedKey]: txt(selected.defaultPrompt),
                  }))
                }
              />
            </div>
          </div>
        </Card>
      )}
    </>
  );
}
