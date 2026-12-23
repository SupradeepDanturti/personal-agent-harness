from __future__ import annotations

from copy import deepcopy
from typing import Any

from harness.core.utils import now_ms

PLAYBOOKS: tuple[dict[str, Any], ...] = (
    {
        "id": "morning-executive-brief",
        "name": "Morning Executive Brief",
        "category": "daily",
        "summary": "Synthesize today's calendar commitments, open goals, and urgent follow-ups into one crisp daily plan.",
        "planTier": "free",
        "safetyBadge": "Read-only synthesis",
        "kind": "workflow",
        "defaultPrompt": "Prepare my morning executive brief covering today's top priorities, upcoming deadlines, open risks, and the three highest-leverage actions to take first.",
        "specialists": [
            {
                "role": "Schedule & Commitment Analyst",
                "prompt": "Review recent notes, active goals, and calendar or message context to list today's time-sensitive commitments and open loops. Cite sources.",
            },
            {
                "role": "Priority & Risk Reviewer",
                "prompt": "Identify blockers, conflicting commitments, and items that could slip today. Rank the top three actions with clear rationale.",
            },
        ],
    },
    {
        "id": "deep-competitor-research",
        "name": "Deep Competitor Research",
        "category": "research",
        "summary": "Run three parallel specialists with verification to map positioning, pricing, and counter-evidence into a grounded report.",
        "planTier": "free",
        "safetyBadge": "Read-only + Markdown report",
        "kind": "workflow",
        "defaultPrompt": "Conduct deep competitor research comparing positioning, pricing tiers, core product strengths, customer complaints, and strategic gaps.",
        "specialists": [
            {
                "role": "Market & Positioning Researcher",
                "prompt": "Investigate primary positioning, target customers, distribution channels, and recent launches. Cite every source.",
            },
            {
                "role": "Pricing & Product Analyst",
                "prompt": "Compare pricing tiers, packaging limits, feature depth, and workflow friction across the competitive landscape. Cite sources.",
            },
            {
                "role": "Counter-Evidence Reviewer",
                "prompt": "Investigate user complaints, switching costs, churn drivers, and claims that lack independent evidence. Flag uncertainties clearly.",
            },
        ],
    },
    {
        "id": "inbox-triage-drafter",
        "name": "Inbox Triage & Draft Plan",
        "category": "communication",
        "summary": "Classify inbound threads by urgency and prepare concrete response drafts without sending anything until you approve.",
        "planTier": "cloud_pro",
        "safetyBadge": "Approval required for sends",
        "kind": "workflow",
        "defaultPrompt": "Triage my recent inbox and open communication threads, group them by urgency, and produce concise draft replies ready for my review before any send.",
        "specialists": [
            {
                "role": "Thread Urgency Classifier",
                "prompt": "Review recent threads and context to separate urgent decisions, delegated waiting items, and low-priority noise. Cite thread references.",
            },
            {
                "role": "Draft & Approval Planner",
                "prompt": "Draft clear, concise replies and list exact recipients, subjects, and follow-up dates for owner review. Do not send messages directly.",
            },
        ],
    },
    {
        "id": "spreadsheet-health-audit",
        "name": "Spreadsheet & Portfolio Audit",
        "category": "finance",
        "summary": "Inspect tracked sheets and numbers for formula drift, stale assumptions, concentration risk, and missing reconciliation notes.",
        "planTier": "cloud_pro",
        "safetyBadge": "Bounded read-only audit",
        "kind": "workflow",
        "defaultPrompt": "Audit my tracked spreadsheets and portfolio notes for broken assumptions, concentration risks, unexpected variances, and items requiring verification.",
        "specialists": [
            {
                "role": "Formula & Anomaly Auditor",
                "prompt": "Check bounded sheet ranges and saved financial notes for inconsistent totals, stale figures, or missing source links. Stay strictly read-only.",
            },
            {
                "role": "Exposure & Summary Analyst",
                "prompt": "Summarize key exposures, recurring obligations, and variance drivers with explicit confidence limits and recommended verification checks.",
            },
        ],
    },
    {
        "id": "change-only-web-monitor",
        "name": "Change-Only Web Monitor",
        "category": "automation",
        "summary": "Schedule a recurring monitor that verifies fresh sources and only notifies your Inbox when material changes occur.",
        "planTier": "cloud_pro",
        "safetyBadge": "Changes-only inbox delivery",
        "kind": "schedule",
        "defaultPrompt": "Check the monitored sources for pricing, release, or policy updates and summarize only verified changes with citations.",
        "scheduleDefaults": {
            "intervalMinutes": 360,
            "deliveryPolicy": "changes_only",
            "timezone": "America/Toronto",
        },
    },
)

_BY_ID: dict[str, dict[str, Any]] = {item["id"]: item for item in PLAYBOOKS}
_ALLOWED_LAUNCH_KEYS = frozenset({"prompt", "model", "modelId", "intervalMinutes", "timezone", "runAt"})


class PlaybookCatalog:
    def list(self) -> list[dict[str, Any]]:
        return [deepcopy(item) for item in PLAYBOOKS]

    def get(self, playbook_id: str) -> dict[str, Any]:
        if not isinstance(playbook_id, str) or playbook_id not in _BY_ID:
            raise ValueError("Playbook not found")
        return deepcopy(_BY_ID[playbook_id])

    def launch(self, runtime, playbook_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if body is not None and not isinstance(body, dict):
            raise ValueError("Invalid playbook launch payload")
        payload = body or {}
        extra = set(payload) - _ALLOWED_LAUNCH_KEYS
        if extra:
            raise ValueError("Unsupported playbook launch fields")
        playbook = self.get(playbook_id)
        raw_prompt = payload.get("prompt")
        if raw_prompt is None:
            prompt = playbook["defaultPrompt"]
        else:
            if not isinstance(raw_prompt, str) or not raw_prompt.strip() or len(raw_prompt) > 12000:
                raise ValueError("Playbook prompt must have 1-12000 characters")
            prompt = raw_prompt.strip()
        model_id = payload.get("modelId") or payload.get("model") or runtime.default_model
        if playbook["kind"] == "workflow":
            if "intervalMinutes" in payload and payload["intervalMinutes"] is not None:
                raise ValueError("intervalMinutes is only supported for schedule playbooks")
            resource = runtime.create_workflow(
                {
                    "prompt": prompt,
                    "specialists": [dict(agent) for agent in playbook["specialists"]],
                    "modelId": model_id,
                }
            )
            runtime.store.append_event(
                "playbook.launched",
                {"playbookId": playbook["id"], "kind": "workflow", "resourceId": resource["id"]},
                resource["id"],
            )
            return {"playbookId": playbook["id"], "kind": "workflow", "resource": resource}
        defaults = playbook["scheduleDefaults"]
        interval_minutes = payload.get("intervalMinutes", defaults["intervalMinutes"])
        if type(interval_minutes) is not int or not 1 <= interval_minutes <= 43200:
            raise ValueError("intervalMinutes must be an integer between 1 and 43200")
        interval_seconds = interval_minutes * 60
        timezone = payload.get("timezone") or runtime.store.get_setting("timezone") or defaults.get("timezone", "America/Toronto")
        run_at = payload.get("runAt") if payload.get("runAt") is not None else now_ms() + interval_seconds * 1000
        resource = runtime.create_schedule(
            {
                "prompt": prompt,
                "modelId": model_id,
                "runAt": run_at,
                "intervalSeconds": interval_seconds,
                "timezone": timezone,
                "deliveryPolicy": defaults["deliveryPolicy"],
                "kind": "task",
            }
        )
        runtime.store.append_event(
            "playbook.launched",
            {"playbookId": playbook["id"], "kind": "schedule", "resourceId": resource["id"]},
        )
        return {"playbookId": playbook["id"], "kind": "schedule", "resource": resource}
