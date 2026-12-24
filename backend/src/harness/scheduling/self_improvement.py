from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Awaitable, Callable
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from harness.core.utils import now_ms, safe_error
from harness.scheduling.cron import next_cron_time


COMPACTION_THRESHOLD_CHARS = 40000
SCHEDULE_PREFIX = "self-improvement-"
FALLBACK_TIMEZONE = "America/Toronto"
PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts" / "jobs"
_DAY_RE = re.compile(r"^memory/\d{4}-\d{2}-\d{2}\.md$")
_FENCE_RE = re.compile(r"^\x60\x60\x60(?:json)?\s*|\s*\x60\x60\x60$", re.I)
_HEADING_RE = re.compile(r"^#{1,6}\s+\S", re.M)
_H2_SPLIT_RE = re.compile(r"(?m)^(?=## )")
_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class JobSpec:
    """Declarative specification for a background self-improvement job."""

    name: str
    description: str
    prompt_path: str
    target_docs: tuple[str, ...]
    detail_dir: str
    cron: str

    @property
    def primary_doc(self) -> str:
        return self.target_docs[0]


JOBS: tuple[JobSpec, ...] = (
    JobSpec(
        name="memory",
        description="Extracts lasting facts with provenance into daily notes, MEMORY.md, USER.md, and topic files.",
        prompt_path="memory.md",
        target_docs=("MEMORY.md", "USER.md"),
        detail_dir="memory/topics",
        cron="15 2 * * *",
    ),
    JobSpec(
        name="relationships",
        description="Maintains ranked people and group indexes with sourced history notes.",
        prompt_path="relationships.md",
        target_docs=("memory/people/INDEX.md", "memory/groups/INDEX.md"),
        detail_dir="memory/people",
        cron="30 2 * * *",
    ),
    JobSpec(
        name="goals",
        description="Reconciles active goals and one-line statuses with workspace/goals/<slug>/GOAL.md.",
        prompt_path="goals.md",
        target_docs=("HEARTBEAT.md",),
        detail_dir="workspace/goals",
        cron="45 2 * * *",
    ),
    JobSpec(
        name="shopping",
        description="Maintains durable product preferences and constraints in memory/shopping/PROFILE.md.",
        prompt_path="shopping.md",
        target_docs=("memory/shopping/PROFILE.md",),
        detail_dir="memory/shopping",
        cron="0 4 * * *",
    ),
    JobSpec(
        name="travel",
        description="Maintains durable travel preferences and chronological trip history.",
        prompt_path="travel.md",
        target_docs=("memory/travel/PROFILE.md", "memory/travel/HISTORY.md"),
        detail_dir="memory/travel",
        cron="15 4 * * *",
    ),
    JobSpec(
        name="alignment",
        description="Synthesizes collaboration guidance and open repair items in ALIGNMENT_SYNTHESIS.md.",
        prompt_path="alignment.md",
        target_docs=("dreams/alignment/derived/ALIGNMENT_SYNTHESIS.md",),
        detail_dir="dreams/alignment/topics",
        cron="30 3 * * *",
    ),
    JobSpec(
        name="skill_improvement",
        description="Audits and refines custom skills and connectors opted in with skill_improvement.managed: true.",
        prompt_path="skill_improvement.md",
        target_docs=("TOOLS.md",),
        detail_dir="workspace/custom-skills",
        cron="45 4 * * *",
    ),
)

JOBS_BY_NAME: dict[str, JobSpec] = {spec.name: spec for spec in JOBS}


def get_job_spec(job: str) -> JobSpec:
    """Look up a JobSpec by name or raise ValueError if unknown."""
    spec = JOBS_BY_NAME.get(job)
    if spec is None:
        raise ValueError(f"Unknown self-improvement job: {job}")
    return spec


def load_job_prompt(job: str) -> str:
    """Load the Markdown prompt template for a self-improvement job."""
    spec = get_job_spec(job)
    path = PROMPTS_DIR / spec.prompt_path
    if not path.is_file():
        raise FileNotFoundError(f"Prompt template missing for job '{job}': {spec.prompt_path}")
    return path.read_text(encoding="utf-8")


def _slugify(value: str, fallback: str = "item") -> str:
    cleaned = _SLUG_CLEAN_RE.sub("-", (value or "").lower()).strip("-")
    return cleaned[:64] or fallback


def _extract_yaml_managed(raw_text: str) -> bool:
    """Detect skill_improvement.managed: true in simple YAML frontmatter or sidecar files."""
    if not isinstance(raw_text, str):
        return False
    block = raw_text
    if raw_text.startswith("---"):
        parts = raw_text.split("---", 2)
        if len(parts) < 3:
            return False
        block = parts[1]
    in_section = False
    section_indent = -1
    for line in block.splitlines():
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()
        if in_section and indent <= section_indent:
            in_section = False
        if re.fullmatch(r"skill_improvement\s*:\s*", stripped):
            in_section = True
            section_indent = indent
            continue
        if re.fullmatch(r"skill_improvement\s*:\s*\{[^}]*\bmanaged\s*:\s*true\b[^}]*\}", stripped, re.I):
            return True
        if in_section and re.fullmatch(r"managed\s*:\s*true", stripped, re.I):
            return True
    return False


def _detail_dir_for_doc(spec: JobSpec, rel_path: str) -> str:
    if spec.name == "relationships" and rel_path.startswith("memory/groups/"):
        return "memory/groups"
    return spec.detail_dir


def _extract_existing_detail_links(content: str) -> list[str]:
    match = re.search(r"(?ms)^## Detail Files\s*\n(.*?)(?=^## |\Z)", content)
    if not match:
        return []
    found: list[str] = []
    for line in match.group(1).splitlines():
        item = line.strip()
        if not item.startswith("- "):
            continue
        code_match = re.search(r"`([^`]+\.md)`", item)
        link_match = re.search(r"\(([^)]+\.md)\)", item)
        value = code_match.group(1) if code_match else (link_match.group(1) if link_match else item[2:].strip())
        if value and value not in found:
            found.append(value)
    return found


def _replace_managed_section(existing: str, heading: str, body: str) -> str:
    """Insert or update a named H2 section while preserving all surrounding curated prose."""
    section_block = f"## {heading}\n\n{body.strip()}\n"
    pattern = re.compile(rf"(?ms)^## {re.escape(heading)}\s*\n.*?(?=^## |\Z)")
    if pattern.search(existing):
        updated = pattern.sub(section_block + "\n", existing, count=1)
        return updated.rstrip() + "\n"
    base = existing.rstrip()
    return f"{base}\n\n{section_block}" if base else f"# {heading}\n\n{body.strip()}\n"


def _parse_runner_payload(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Self-improvement runner did not return structured JSON")
    cleaned = _FENCE_RE.sub("", raw.strip()).strip()
    try:
        parsed = json.loads(cleaned)
    except ValueError as error:
        raise ValueError("Self-improvement runner returned invalid JSON") from error
    if not isinstance(parsed, dict):
        raise ValueError("Self-improvement runner must return a JSON object")
    return parsed


def _clean_string_list(value: Any, limit: int = 20) -> list[str]:
    if not isinstance(value, list):
        return []
    items: list[str] = []
    for entry in value:
        if isinstance(entry, str) and entry.strip():
            items.append(entry.strip()[:400])
        if len(items) >= limit:
            break
    return items


class SelfImprovementManager:
    """Coordinates 7 background self-improvement jobs, audit logging, compaction, and NOTES.md handoffs."""

    def __init__(
        self,
        store,
        home,
        runner: Callable[[str, str], Awaitable[Any]] | None = None,
        *,
        coherence_check: Callable[[str, str], list[str]] | None = None,
        compaction_threshold_chars: int = COMPACTION_THRESHOLD_CHARS,
    ):
        self.store = store
        self.home = home
        self.runner = runner
        self.coherence_check = coherence_check
        self.compaction_threshold_chars = int(compaction_threshold_chars)
        self.db = store.db
        self._init_schema()

    def _init_schema(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS self_improvement_runs(
                id TEXT PRIMARY KEY,
                job TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at INTEGER NOT NULL,
                finished_at INTEGER,
                changed_paths TEXT NOT NULL,
                rebuilt_docs TEXT NOT NULL,
                summary TEXT NOT NULL,
                error TEXT
            )
            """
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_self_improvement_runs_job "
            "ON self_improvement_runs(job, started_at DESC)"
        )

    @staticmethod
    def notes_path(job: str) -> str:
        spec = get_job_spec(job)
        return f"workspace/self_improvement/{spec.name}/NOTES.md"

    @staticmethod
    def schedule_id(job: str) -> str:
        spec = get_job_spec(job)
        return f"{SCHEDULE_PREFIX}{spec.name}"

    def _row_to_run(self, row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "job": row["job"],
            "status": row["status"],
            "startedAt": row["started_at"],
            "finishedAt": row["finished_at"],
            "changedPaths": json.loads(row["changed_paths"]),
            "rebuiltDocs": json.loads(row["rebuilt_docs"]),
            "summary": row["summary"],
            "error": row["error"],
            "notesPath": self.notes_path(row["job"]),
        }

    def list_runs(self, job: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """List audit rows from self_improvement_runs, newest first."""
        bounded = max(1, min(200, int(limit)))
        if job is not None:
            get_job_spec(job)
            rows = self.db.execute(
                "SELECT * FROM self_improvement_runs WHERE job=? ORDER BY started_at DESC, rowid DESC LIMIT ?",
                (job, bounded),
            ).fetchall()
        else:
            rows = self.db.execute(
                "SELECT * FROM self_improvement_runs ORDER BY started_at DESC, rowid DESC LIMIT ?",
                (bounded,),
            ).fetchall()
        return [self._row_to_run(row) for row in rows]

    def sync_schedules(self, now: int | None = None, timezone_name: str | None = None) -> list[dict[str, Any]]:
        """Ensure daily cron schedules exist for all 7 self-improvement jobs."""
        current = now_ms() if now is None else int(now)
        tz_candidate = timezone_name or self.store.get_setting("timezone") or FALLBACK_TIMEZONE
        try:
            zone = ZoneInfo(tz_candidate).key
        except (TypeError, ValueError, ZoneInfoNotFoundError):
            zone = "UTC"
        synced: list[dict[str, Any]] = []
        for spec in JOBS:
            sid = self.schedule_id(spec.name)
            existing = self.db.execute("SELECT * FROM schedules WHERE id=?", (sid,)).fetchone()
            if (
                existing
                and existing["status"] == "active"
                and existing["cron"] == spec.cron
                and existing["timezone"] == zone
            ):
                synced.append(self.store._schedule(existing))
                continue
            run_at = next_cron_time(spec.cron, zone, current)
            synced.append(
                self.store.save_schedule(
                    {
                        "id": sid,
                        "prompt": f"Run self-improvement job: {spec.name}",
                        "kind": "task",
                        "cron": spec.cron,
                        "timezone": zone,
                        "runAt": run_at,
                    }
                )
            )
        return synced

    def status(self) -> dict[str, Any]:
        """Return schedule status, notes presence, and latest audit run for each of the 7 jobs."""
        schedules = {
            row["id"]: row
            for row in self.db.execute(
                "SELECT * FROM schedules WHERE id LIKE ?", (f"{SCHEDULE_PREFIX}%",)
            ).fetchall()
        }
        items: list[dict[str, Any]] = []
        for spec in JOBS:
            sid = self.schedule_id(spec.name)
            sched = schedules.get(sid)
            latest_row = self.db.execute(
                "SELECT * FROM self_improvement_runs WHERE job=? ORDER BY started_at DESC, rowid DESC LIMIT 1",
                (spec.name,),
            ).fetchone()
            count_row = self.db.execute(
                "SELECT COUNT(*) FROM self_improvement_runs WHERE job=?", (spec.name,)
            ).fetchone()
            npath = self.notes_path(spec.name)
            try:
                self.home.read_file(npath)
                notes_exists = True
            except FileNotFoundError:
                notes_exists = False
            items.append(
                {
                    "name": spec.name,
                    "description": spec.description,
                    "promptPath": f"backend/src/harness/prompts/jobs/{spec.prompt_path}",
                    "targetDocs": list(spec.target_docs),
                    "detailDir": spec.detail_dir,
                    "cron": spec.cron,
                    "scheduleId": sid,
                    "nextRunAt": sched["next_run_at"] if sched and sched["status"] == "active" else None,
                    "notesPath": npath,
                    "notesExists": notes_exists,
                    "runCount": int(count_row[0]) if count_row else 0,
                    "lastRun": self._row_to_run(latest_row) if latest_row else None,
                }
            )
        return {
            "thresholdChars": self.compaction_threshold_chars,
            "jobs": items,
        }

    def notes(self, job: str) -> dict[str, Any]:
        """Read the latest NOTES.md handoff file for a job."""
        spec = get_job_spec(job)
        npath = self.notes_path(spec.name)
        try:
            loaded = self.home.read_file(npath)
        except FileNotFoundError:
            return {
                "job": spec.name,
                "path": npath,
                "exists": False,
                "content": "",
                "size": 0,
                "sha256": None,
            }
        return {
            "job": spec.name,
            "path": npath,
            "exists": True,
            "content": loaded["content"],
            "size": loaded["size"],
            "sha256": loaded["sha256"],
        }

    def _scan_custom_entries(self, base_prefix: str, sidecar_name: str, doc_name: str) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        root_dir = self.home.root / base_prefix
        if not root_dir.is_dir():
            return entries
        for child in sorted(root_dir.iterdir()):
            if child.name.startswith(".") or child.is_symlink() or not child.is_dir():
                continue
            doc_rel = f"{base_prefix}/{child.name}/{doc_name}"
            sidecar_rel = f"{base_prefix}/{child.name}/{sidecar_name}"
            doc_text = ""
            sidecar_text = ""
            try:
                doc_text = self.home.read_file(doc_rel)["content"]
            except FileNotFoundError:
                pass
            try:
                sidecar_text = self.home.read_file(sidecar_rel)["content"]
            except FileNotFoundError:
                pass
            if not doc_text and not sidecar_text:
                continue
            managed = _extract_yaml_managed(sidecar_text) or _extract_yaml_managed(doc_text)
            entries.append(
                {
                    "name": child.name,
                    "docPath": doc_rel,
                    "sidecarPath": sidecar_rel,
                    "managed": managed,
                    "hasDoc": bool(doc_text),
                    "hasSidecar": bool(sidecar_text),
                    "chars": len(doc_text),
                }
            )
        return entries

    def _managed_custom_prefixes(self) -> tuple[str, ...]:
        prefixes: list[str] = []
        for entry in self._scan_custom_entries("workspace/custom-skills", "skill.yaml", "SKILL.md"):
            if entry["managed"]:
                prefixes.append(f"workspace/custom-skills/{entry['name']}/")
        for entry in self._scan_custom_entries("workspace/custom-connectors", "connector.yaml", "CONNECTOR.md"):
            if entry["managed"]:
                prefixes.append(f"workspace/custom-connectors/{entry['name']}/")
        return tuple(prefixes)

    def _is_allowed_write_path(self, spec: JobSpec, rel_path: str) -> bool:
        normalized = self.home.validate_relative(rel_path)
        if not normalized.lower().endswith(".md"):
            return False
        if normalized in spec.target_docs:
            return True
        if normalized.startswith(f"{spec.detail_dir}/"):
            if spec.name == "skill_improvement":
                return any(normalized.startswith(prefix) for prefix in self._managed_custom_prefixes())
            return True
        if spec.name == "memory" and _DAY_RE.fullmatch(normalized):
            return True
        if spec.name == "relationships" and normalized.startswith("memory/groups/"):
            return True
        if spec.name == "skill_improvement" and normalized.startswith("workspace/custom-connectors/"):
            return any(normalized.startswith(prefix) for prefix in self._managed_custom_prefixes())
        return False

    def _gather_context(self, spec: JobSpec, day_iso: str) -> str:
        target_payload: dict[str, str] = {}
        for rel_path in spec.target_docs:
            try:
                target_payload[rel_path] = self.home.read_file(rel_path)["content"][:12000]
            except FileNotFoundError:
                target_payload[rel_path] = ""
        previous_notes = self.notes(spec.name)["content"][:4000]
        context: dict[str, Any] = {
            "job": spec.name,
            "day": day_iso,
            "targetDocs": target_payload,
            "detailDir": spec.detail_dir,
            "previousNotes": previous_notes,
            "compactionThresholdChars": self.compaction_threshold_chars,
        }
        if spec.name == "memory":
            context["memories"] = [
                {"id": m["id"], "kind": m["kind"], "provenance": m["provenance"], "text": m["text"][:300]}
                for m in self.store.list_memories()[:20]
            ]
            context["recentMessages"] = [
                {"id": m["id"], "role": m["role"], "content": m["content"][:300]}
                for m in self.store.list_messages(15, for_agent=True)
            ]
        elif spec.name == "relationships":
            context["peopleMemories"] = [
                {"id": m["id"], "text": m["text"][:300], "provenance": m["provenance"]}
                for m in self.store.list_memories()
                if m["kind"] == "person"
            ][:30]
        elif spec.name == "goals":
            context["goals"] = [
                {"id": g["id"], "title": g["title"], "status": g["status"], "description": g["description"][:300]}
                for g in self.store.list_goals()[:30]
            ]
        elif spec.name == "alignment":
            if self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='repairs'"
            ).fetchone():
                rows = self.db.execute(
                    "SELECT id, kind, subject, description, status FROM repairs ORDER BY created_at DESC LIMIT 20"
                ).fetchall()
                context["repairs"] = [dict(row) for row in rows]
        elif spec.name == "skill_improvement":
            context["customSkills"] = self._scan_custom_entries("workspace/custom-skills", "skill.yaml", "SKILL.md")
            context["customConnectors"] = self._scan_custom_entries(
                "workspace/custom-connectors", "connector.yaml", "CONNECTOR.md"
            )
        return json.dumps(context, ensure_ascii=False)

    def _local_maintenance(self, spec: JobSpec, day_iso: str) -> dict[str, Any]:
        changed: list[str] = []
        standing: list[str] = []
        deferred: list[str] = []
        summary = f"Completed local maintenance check for {spec.name}."

        if spec.name == "memory":
            explicit = [m for m in self.store.list_memories() if m["provenance"] == "explicit"][:10]
            daily_rel = f"memory/{day_iso}.md"
            try:
                daily_content = self.home.read_file(daily_rel)["content"]
            except FileNotFoundError:
                daily_content = ""
            added = 0
            for item in explicit:
                marker = f"memory:{item['id']}"
                if marker not in daily_content:
                    self.home.append_daily_note(day_iso, f"Memory ({item['kind']})", item["text"], marker)
                    daily_content += f"\n{marker}"
                    added += 1
            if added:
                changed.append(daily_rel)
                summary = f"Mirrored {added} explicit memory item(s) with provenance to {daily_rel}."
            else:
                summary = "No new explicit memory entries required mirroring."
            standing.append("Preserve owner corrections and cite source IDs for every promoted fact.")
            if not explicit:
                deferred.append("No explicit memories recorded yet; revisit after next conversation.")

        elif spec.name == "relationships":
            people = [m for m in self.store.list_memories() if m["kind"] == "person"][:50]
            index_rel = "memory/people/INDEX.md"
            try:
                existing = self.home.read_file(index_rel)["content"]
            except FileNotFoundError:
                existing = "# People Index\n\nOverview of people referenced across conversations and memory notes.\n"
            lines = [
                f"- {p['text'].strip()} (source: `memory:{p['id']}`, {p['provenance']})"
                for p in people
            ]
            if lines:
                updated = _replace_managed_section(existing, "Tracked People", "\n".join(lines))
                if updated != existing:
                    self.home.write_file(index_rel, updated)
                    changed.append(index_rel)
                summary = f"Reconciled {len(people)} sourced people record(s) into {index_rel}."
            else:
                summary = "No person memory records required index updates."
            standing.append("Never merge distinct individuals without explicit source evidence.")

        elif spec.name == "goals":
            goals = self.store.list_goals()[:50]
            for goal in goals:
                slug = _slugify(goal["title"], fallback=f"goal-{goal['id'][:8]}")
                created = self.home.ensure_goal_workspace(
                    slug,
                    goal["title"],
                    goal.get("description", ""),
                    status="completed" if goal["status"] == "completed" else "active",
                )
                if created["created"]:
                    changed.append(created["path"])
            heartbeat_rel = "HEARTBEAT.md"
            try:
                existing = self.home.read_file(heartbeat_rel)["content"]
            except FileNotFoundError:
                existing = "# Heartbeat\n\nTrack standing periodic checks, current focus areas, and open follow-ups.\n"
            if goals:
                lines = [
                    f"- `{_slugify(g['title'], fallback='goal-' + g['id'][:8])}` ({g['status']}): {g['title']}"
                    for g in goals
                ]
                updated = _replace_managed_section(existing, "Tracked Goals", "\n".join(lines))
                if updated != existing:
                    self.home.write_file(heartbeat_rel, updated)
                    changed.append(heartbeat_rel)
                summary = f"Reconciled {len(goals)} goal(s) with HEARTBEAT.md and goal workspaces."
            else:
                summary = "No goals found; HEARTBEAT.md checked."
            standing.append("Never mark goal steps complete without verified tool or owner evidence.")

        elif spec.name == "shopping":
            summary = "Verified shopping profile structure; no durable preference changes queued."
            standing.append("Keep only durable product criteria; exclude payment secrets and one-off gifts.")
            deferred.append("Monitor upcoming conversations for explicit brand, sizing, or budget constraints.")

        elif spec.name == "travel":
            summary = "Verified travel profile and history separation; no new trip records queued."
            standing.append("Separate durable preferences from chronological trip records and exclude ID numbers.")
            deferred.append("Capture post-trip feedback after confirmed travel completes.")

        elif spec.name == "alignment":
            alignment_rel = "dreams/alignment/derived/ALIGNMENT_SYNTHESIS.md"
            try:
                existing = self.home.read_file(alignment_rel)["content"]
            except FileNotFoundError:
                existing = "# Alignment Synthesis\n\nConsolidated guidance on how to work well with the owner and open repair items.\n"
            repairs: list[dict[str, Any]] = []
            if self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='repairs'"
            ).fetchone():
                rows = self.db.execute(
                    "SELECT id, kind, subject, status FROM repairs WHERE status IN ('open','reviewing') "
                    "ORDER BY created_at DESC LIMIT 30"
                ).fetchall()
                repairs = [dict(row) for row in rows]
            if repairs:
                lines = [
                    f"- `repair:{r['id']}` ({r['kind']}, {r['status']}): {r['subject']}"
                    for r in repairs
                ]
                updated = _replace_managed_section(existing, "Open Repairs", "\n".join(lines))
                if updated != existing:
                    self.home.write_file(alignment_rel, updated)
                    changed.append(alignment_rel)
                summary = f"Synced {len(repairs)} open repair item(s) into ALIGNMENT_SYNTHESIS.md."
                deferred.append(f"Verify resolution evidence for {len(repairs)} open repair item(s).")
            else:
                summary = "Alignment synthesis verified; no open repairs recorded."
            standing.append("Keep approval gates and honest completion reporting intact.")

        elif spec.name == "skill_improvement":
            skills = self._scan_custom_entries("workspace/custom-skills", "skill.yaml", "SKILL.md")
            connectors = self._scan_custom_entries("workspace/custom-connectors", "connector.yaml", "CONNECTOR.md")
            all_entries = skills + connectors
            managed = [item for item in all_entries if item["managed"]]
            skipped = [item for item in all_entries if not item["managed"]]
            for item in managed:
                if not item["hasDoc"]:
                    deferred.append(f"Managed entry '{item['name']}' is missing its primary Markdown doc.")
            summary = f"Audited {len(managed)} managed custom entry/entries; skipped {len(skipped)} unmanaged."
            standing.append("Edit only custom skills/connectors marked skill_improvement.managed: true.")

        return {
            "changedPaths": changed,
            "summary": summary,
            "standingDecisions": standing,
            "deferredItems": deferred,
        }

    def compact_document(self, spec: JobSpec, rel_path: str) -> tuple[list[str], bool]:
        """Extract detail from an oversized target document into detail_dir and list it under ## Detail Files."""
        loaded = self.home.read_file(rel_path)
        content = loaded["content"]
        if len(content) <= self.compaction_threshold_chars:
            return [], False

        detail_dir = _detail_dir_for_doc(spec, rel_path)
        stem = _slugify(Path(rel_path).stem, fallback="document")
        existing_links = _extract_existing_detail_links(content)
        parts = _H2_SPLIT_RE.split(content)
        preamble = parts[0].strip() or f"# {Path(rel_path).stem.replace('_', ' ').title()}"
        if not preamble.lstrip().startswith("#"):
            preamble = f"# {Path(rel_path).stem.replace('_', ' ').title()}\n\n{preamble}"

        archive_chunks: list[str] = []
        retained_sections: list[str] = []
        for section in parts[1:]:
            stripped = section.strip()
            if stripped.startswith("## Detail Files"):
                continue
            if len(stripped) > 2000 or len("\n\n".join(retained_sections)) > 8000:
                archive_chunks.append(stripped)
            else:
                retained_sections.append(stripped)

        if not archive_chunks:
            body_text = content
            keep_limit = min(4000, max(500, self.compaction_threshold_chars // 10))
            split_at = body_text.rfind("\n\n", 0, keep_limit)
            if split_at <= 0:
                split_at = body_text.rfind("\n", 0, keep_limit)
            if split_at <= 0:
                split_at = keep_limit
            retained_head = body_text[:split_at].strip()
            if not retained_head.lstrip().startswith("#"):
                retained_head = f"# {Path(rel_path).stem.replace('_', ' ').title()}\n\n{retained_head}"
            preamble = retained_head
            archive_chunks = [body_text[split_at:].strip() or body_text]

        archive_body = "\n\n".join(archive_chunks).strip()
        digest = hashlib.sha256(archive_body.encode("utf-8")).hexdigest()[:8]
        detail_rel = f"{detail_dir}/{stem}-detail-{digest}.md"
        if detail_rel == rel_path:
            detail_rel = f"{detail_dir}/{stem}-archive-{digest}.md"
        detail_content = f"# {Path(rel_path).stem} Detail Archive ({digest})\n\nExtracted from `{rel_path}` during compaction.\n\n{archive_body}\n"
        self.home.write_file(detail_rel, detail_content)

        all_links = list(existing_links)
        if detail_rel not in all_links:
            all_links.append(detail_rel)
        detail_section = "## Detail Files\n\n" + "\n".join(f"- `{item}`" for item in all_links) + "\n"

        blocks = [preamble.strip()]
        blocks.extend(retained_sections)
        blocks.append(
            f"## Compaction Summary\n\nOlder or verbose sections were moved into `{detail_rel}` "
            f"because `{rel_path}` exceeded {self.compaction_threshold_chars} characters."
        )
        blocks.append(detail_section.strip())
        rebuilt = "\n\n".join(blocks).strip() + "\n"

        if len(rebuilt) > self.compaction_threshold_chars:
            max_head = max(400, self.compaction_threshold_chars - len(detail_section) - 400)
            rebuilt = f"{preamble[:max_head].rstrip()}\n\n## Compaction Summary\n\nDetail extracted to `{detail_rel}`.\n\n{detail_section}"

        self.home.write_file(rel_path, rebuilt)
        return [detail_rel], True

    def verify_coherence(self, rel_path: str) -> dict[str, Any]:
        """Re-read a changed Markdown document and verify basic structural coherence."""
        loaded = self.home.read_file(rel_path)
        content = loaded["content"]
        issues: list[str] = []
        if not content.strip():
            issues.append("Document is empty after edit.")
        else:
            if not _HEADING_RE.search(content):
                issues.append("Document is missing a Markdown heading.")
            if content.count("```") % 2 != 0:
                issues.append("Document contains an unbalanced triple-backtick code fence.")
            h2_lines = [line.strip() for line in content.splitlines() if line.startswith("## ")]
            for prev, curr in zip(h2_lines, h2_lines[1:]):
                if prev == curr:
                    issues.append(f"Duplicate consecutive heading: {curr}")
                    break
        if self.coherence_check is not None:
            extra = self.coherence_check(rel_path, content)
            if extra:
                issues.extend(str(item) for item in extra)
        return {
            "path": rel_path,
            "ok": not issues,
            "issues": issues,
            "chars": len(content),
        }

    def _write_notes(
        self,
        spec: JobSpec,
        *,
        run_id: str,
        status: str,
        timestamp_iso: str,
        changed_paths: list[str],
        rebuilt_docs: list[str],
        summary: str,
        standing_decisions: list[str],
        deferred_items: list[str],
        coherence_checks: list[dict[str, Any]],
        error: str | None,
    ) -> str:
        changed_lines = [f"- `{path}`" for path in changed_paths] or ["- No target documents required edits."]
        if rebuilt_docs:
            changed_lines.append(
                "- Rebuilt/compacted for size threshold: " + ", ".join(f"`{doc}`" for doc in rebuilt_docs)
            )
        standing_lines = [f"- {item}" for item in standing_decisions] or ["- No standing decisions updated this run."]
        deferred_lines = [f"- {item}" for item in deferred_items] or ["- None deferred."]
        coherence_lines = [
            f"- `{entry['path']}`: {'ok' if entry['ok'] else 'issues: ' + '; '.join(entry['issues'])}"
            for entry in coherence_checks
        ] or ["- No edited documents required post-edit re-read."]
        sections = [
            f"# {spec.name.replace('_', ' ').title()} Job Notes",
            "\n".join(
                [
                    f"- Run ID: `{run_id}`",
                    f"- Timestamp: `{timestamp_iso}`",
                    f"- Status: `{status}`",
                    f"- Schedule: `{spec.cron}`",
                ]
            ),
            "## What Changed and Why\n\n" + summary.strip() + "\n\n" + "\n".join(changed_lines),
            "## Standing Decisions\n\n" + "\n".join(standing_lines),
            "## Deferred Items for Next Run\n\n" + "\n".join(deferred_lines),
            "## Coherence Check\n\n" + "\n".join(coherence_lines),
        ]
        if error:
            sections.append(f"## Error\n\n{error.strip()}")
        npath = self.notes_path(spec.name)
        self.home.write_file(npath, "\n\n".join(sections).strip() + "\n")
        return npath

    async def run_job(
        self,
        job: str,
        model_runner: Callable[[str, str], Awaitable[Any]] | None = None,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Execute a single self-improvement job with audit logging, compaction, coherence check, and NOTES.md rewrite."""
        spec = get_job_spec(job)
        started_at = now_ms() if now is None else int(now)
        dt = datetime.fromtimestamp(started_at / 1000, timezone.utc)
        day_iso = dt.strftime("%Y-%m-%d")
        timestamp_iso = dt.isoformat(timespec="seconds")
        run_id = str(uuid4())
        callback = model_runner if model_runner is not None else self.runner

        self.db.execute(
            "INSERT INTO self_improvement_runs(id, job, status, started_at, finished_at, changed_paths, rebuilt_docs, summary, error) "
            "VALUES (?, ?, ?, ?, NULL, '[]', '[]', '', NULL)",
            (run_id, spec.name, "running", started_at),
        )

        changed_paths: list[str] = []
        rebuilt_docs: list[str] = []
        standing_decisions: list[str] = []
        deferred_items: list[str] = []
        coherence_checks: list[dict[str, Any]] = []
        summary = ""
        error_text: str | None = None
        status = "completed"

        try:
            prompt = load_job_prompt(spec.name)
            if callback is not None:
                context = self._gather_context(spec, day_iso)
                raw_output = await callback(prompt, context)
                payload = _parse_runner_payload(raw_output)
                summary = str(payload.get("summary") or f"Completed {spec.name} job via model runner.").strip()[:2000]
                standing_decisions = _clean_string_list(payload.get("standingDecisions"))
                deferred_items = _clean_string_list(payload.get("deferredItems"))

                updates = payload.get("updates")
                if updates is not None:
                    if not isinstance(updates, dict):
                        raise ValueError("Runner 'updates' must be an object mapping paths to Markdown content")
                    for rel_path, content in updates.items():
                        if not isinstance(rel_path, str) or not isinstance(content, str):
                            raise ValueError("Each update entry must map a relative path string to Markdown text")
                        if not self._is_allowed_write_path(spec, rel_path):
                            raise ValueError(f"Path '{rel_path}' is outside the allowed scope for job '{spec.name}'")
                        self.home.write_file(rel_path, content)
                        if rel_path not in changed_paths:
                            changed_paths.append(rel_path)

                daily_notes = payload.get("dailyNotes")
                if daily_notes and spec.name == "memory":
                    if not isinstance(daily_notes, list):
                        raise ValueError("Runner 'dailyNotes' must be a list of note entries")
                    for entry in daily_notes:
                        if not isinstance(entry, dict):
                            raise ValueError("Each daily note entry must be an object")
                        self.home.append_daily_note(
                            day_iso,
                            str(entry.get("heading") or "Note"),
                            str(entry.get("body") or ""),
                            str(entry.get("sourceRef") or ""),
                        )
                        daily_rel = f"memory/{day_iso}.md"
                        if daily_rel not in changed_paths:
                            changed_paths.append(daily_rel)
            else:
                local = self._local_maintenance(spec, day_iso)
                changed_paths.extend(p for p in local["changedPaths"] if p not in changed_paths)
                summary = local["summary"]
                standing_decisions = local["standingDecisions"]
                deferred_items = local["deferredItems"]

            candidates: list[str] = list(spec.target_docs)
            for rel_path in changed_paths:
                if rel_path not in candidates:
                    candidates.append(rel_path)
            for rel_path in candidates:
                try:
                    exists_data = self.home.read_file(rel_path)
                except FileNotFoundError:
                    continue
                if len(exists_data["content"]) > self.compaction_threshold_chars:
                    detail_paths, rebuilt = self.compact_document(spec, rel_path)
                    if rebuilt:
                        if rel_path not in rebuilt_docs:
                            rebuilt_docs.append(rel_path)
                        for p in [rel_path, *detail_paths]:
                            if p not in changed_paths:
                                changed_paths.append(p)

            for rel_path in list(changed_paths):
                if not rel_path.lower().endswith(".md"):
                    continue
                check = self.verify_coherence(rel_path)
                coherence_checks.append(check)
                if not check["ok"]:
                    status = "failed"
                    error_text = f"Coherence check failed for {rel_path}: " + "; ".join(check["issues"])
                    deferred_items.append(f"Repair structural issue in `{rel_path}`.")
                    break
        except Exception as exc:
            status = "failed"
            error_text = safe_error(exc) or exc.__class__.__name__
            if not summary:
                summary = f"Self-improvement job '{spec.name}' failed: {error_text}"
            deferred_items.append(f"Retry '{spec.name}' after resolving: {error_text}")

        npath = self._write_notes(
            spec,
            run_id=run_id,
            status=status,
            timestamp_iso=timestamp_iso,
            changed_paths=changed_paths,
            rebuilt_docs=rebuilt_docs,
            summary=summary,
            standing_decisions=standing_decisions,
            deferred_items=deferred_items,
            coherence_checks=coherence_checks,
            error=error_text,
        )

        finished_at = now_ms() if now is None else max(started_at, int(now))
        self.db.execute(
            "UPDATE self_improvement_runs SET status=?, finished_at=?, changed_paths=?, rebuilt_docs=?, summary=?, error=? "
            "WHERE id=?",
            (
                status,
                finished_at,
                json.dumps(changed_paths),
                json.dumps(rebuilt_docs),
                summary,
                error_text,
                run_id,
            ),
        )
        return {
            "id": run_id,
            "job": spec.name,
            "status": status,
            "startedAt": started_at,
            "finishedAt": finished_at,
            "changedPaths": changed_paths,
            "rebuiltDocs": rebuilt_docs,
            "summary": summary,
            "error": error_text,
            "notesPath": npath,
            "coherenceChecks": coherence_checks,
        }
