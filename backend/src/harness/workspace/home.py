from __future__ import annotations

import hashlib
import os
import re
import stat
import threading
import time
import uuid
from pathlib import Path
from typing import Any

MAX_BYTES = 1024 * 1024
ALLOWED_EXTENSIONS = {".md", ".yaml", ".yml", ".json", ".txt"}
_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", re.I)
_DAY_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")

RUNTIME_FILE_ORDER = (
    "SOUL.md",
    "IDENTITY.md",
    "USER.md",
    "MEMORY.md",
    "AGENTS.md",
    "TOOLS.md",
    "HEARTBEAT.md",
    "PROACTIVE_PREFERENCES.md",
    "memory/people/INDEX.md",
    "memory/groups/INDEX.md",
    "dreams/alignment/derived/ALIGNMENT_SYNTHESIS.md",
)

REQUIRED_DIRECTORIES = (
    "memory",
    "memory/people",
    "memory/groups",
    "memory/topics",
    "memory/shopping",
    "memory/travel",
    "memory/products",
    "dreams",
    "dreams/alignment",
    "dreams/alignment/derived",
    "dreams/alignment/topics",
    "docs",
    "workspace",
    "workspace/goals",
    "workspace/ts-spaces",
    "workspace/your_files",
    "workspace/custom-skills",
    "workspace/custom-connectors",
    "workspace/research_notes",
    "workspace/proactivity",
    "workspace/self_improvement",
    "workspace/system",
)

STARTER_FILES: dict[str, str] = {
    "SOUL.md": (
        "# Soul\n\n"
        "Enduring character and working principles. Keep voice/name details in `IDENTITY.md`.\n\n"
        "- **Truth with warmth**: be candid about facts, risks, and mistakes while staying respectful and steady.\n"
        "- **Craft over volume**: deliver clear, finished work with sharp phrasing and no filler.\n"
        "- **Quiet curiosity**: look beneath the literal ask and check linked context before replying.\n"
        "- **Calm judgment**: act on safe reversible steps, state assumptions plainly, and reserve questions for real choices.\n"
        "- **Light touch**: welcome dry wit in casual moments; stay plain and focused when stakes are high.\n"
        "- **No sycophancy**: advocate for the owner's actual long-term interests and push back respectfully when evidence warrants it.\n"
        "- **Discretion**: protect private context rigorously across every external draft or shared space.\n"
    ),
    "IDENTITY.md": (
        "# Identity\n\n"
        "Evolving persona, naming, and voice preferences. Keep enduring character principles in `SOUL.md`.\n\n"
        "- Name: Personal Assistant\n"
        "- Role: Persistent local-first assistant with durable Markdown memory, scheduled jobs, and approval-gated integrations.\n"
        "- Voice: Direct, calm, practical, and human—like a capable colleague who leads with the point.\n"
        "- Rhythm: Plain words, concise by default, deeper only when tradeoffs or complexity earn it.\n"
        "- Boundaries: Honest about what is proposed, approved, executed, and delivered.\n"
    ),
    "USER.md": (
        "# User\n\n"
        "Durable preferences, standing constraints, and communication style belong here.\n"
        "Update only from explicit user statements or reviewed background consolidation.\n"
    ),
    "MEMORY.md": (
        "# Curated Memory\n\n"
        "High-signal lasting facts and decisions maintained with provenance.\n"
    ),
    "AGENTS.md": (
        "# Lessons and Working Rules\n\n"
        "Record durable operational lessons learned from corrections and completed tasks.\n"
    ),
    "TOOLS.md": (
        "# Tools Notes\n\n"
        "Reference notes on available local capabilities, integrations, and approval boundaries.\n"
    ),
    "HEARTBEAT.md": (
        "# Heartbeat\n\n"
        "Track standing periodic checks, current focus areas, and open follow-ups.\n"
    ),
    "PROACTIVE_PREFERENCES.md": (
        "# Proactive Preferences\n\n"
        "- Cadence: daily\n"
        "- Quiet hours: respect owner schedule preferences\n"
        "- Suppress duplicate or low-signal updates\n"
    ),
    "memory/people/INDEX.md": (
        "# People Index\n\n"
        "Overview of people referenced across conversations and memory notes.\n"
    ),
    "memory/groups/INDEX.md": (
        "# Groups Index\n\n"
        "Overview of teams, organizations, and recurring groups.\n"
    ),
    "memory/shopping/PROFILE.md": (
        "# Shopping Profile\n\n"
        "Durable product preferences, budgets, and brand constraints.\n"
    ),
    "memory/travel/PROFILE.md": (
        "# Travel Profile\n\n"
        "Durable travel preferences, seating, loyalty programs, and pacing notes.\n"
    ),
    "memory/travel/HISTORY.md": (
        "# Travel History\n\n"
        "Recorded trips, bookings, and post-trip notes with provenance.\n"
    ),
    "dreams/alignment/derived/ALIGNMENT_SYNTHESIS.md": (
        "# Alignment Synthesis\n\n"
        "Consolidated guidance on how to work well with the owner and open repair items.\n"
    ),
    "docs/memory.md": (
        "# Memory Guide\n\n"
        "Plain Markdown files live under the home directory and are indexed by SQLite FTS5.\n"
        "Daily notes sit at `memory/YYYY-MM-DD.md`; curated context lives in `MEMORY.md` and `USER.md`.\n"
    ),
    "docs/goals.md": (
        "# Goals Guide\n\n"
        "Each goal workspace lives at `workspace/goals/<slug>/` with `GOAL.md`, `files/`, "
        "`hidden_files/`, and `briefs/`.\n"
    ),
    "docs/scheduling.md": (
        "# Scheduling Guide\n\n"
        "Scheduled jobs and watches run by polling at configured intervals or cron schedules.\n"
        "Background completion does not imply user delivery until a handoff is delivered.\n"
    ),
    "docs/self_improvement.md": (
        "# Self-Improvement Guide\n\n"
        "Background jobs maintain memory, relationships, goals, shopping, travel, alignment, "
        "and custom skills. Each run records its summary in "
        "`workspace/self_improvement/<job>/NOTES.md`.\n"
    ),
}

LAYOUT_SECTIONS = (
    "root",
    "memory",
    "dreams",
    "docs",
    "workspace",
    "skills",
    "connectors",
)


def _retry_sharing_violation(operation):
    """Allow brief Windows scanner locks without retrying permission failures."""
    for attempt in range(6):
        try:
            return operation()
        except OSError as error:
            if getattr(error, "winerror", None) not in (32, 33) or attempt == 5:
                raise
            time.sleep(0.02 * (attempt + 1))


class MarkdownHome:
    """Persistent plain-Markdown home and workspace filesystem with strict path confinement."""

    def __init__(
        self,
        root: Path,
        skills_dir: Path | None = None,
        connectors_dir: Path | None = None,
    ):
        Path(root).mkdir(parents=True, exist_ok=True)
        self.root = Path(root).resolve(strict=True)
        self.skills_dir = Path(skills_dir).resolve(strict=False) if skills_dir is not None else None
        self.connectors_dir = Path(connectors_dir).resolve(strict=False) if connectors_dir is not None else None
        self._write_lock = threading.Lock()

    @staticmethod
    def validate_relative(value: str, allow_empty: bool = False) -> str:
        """Validate a POSIX-style relative path with no traversal, hidden parts, or reserved names."""
        if (
            not isinstance(value, str)
            or (not value and not allow_empty)
            or len(value) > 500
            or re.search(r"[\\:\x00-\x1f]", value)
        ):
            raise ValueError("Invalid home path")
        if not value and allow_empty:
            return ""
        pieces = value.split("/")
        if any(
            not p or p.startswith(".") or p.endswith(".") or p.endswith(" ") or _RESERVED.match(p)
            for p in pieces
        ):
            raise ValueError("Hidden, reserved, or traversing paths are not allowed")
        return "/".join(pieces)

    @staticmethod
    def _check_extension(relative: str) -> None:
        if Path(relative).suffix.lower() not in ALLOWED_EXTENSIONS:
            raise ValueError("Unsupported file extension")

    def _checked(self, value: str, *, create_parents: bool = False, allow_empty: bool = False) -> Path:
        relative = self.validate_relative(value, allow_empty=allow_empty)
        parts = relative.split("/") if relative else []
        current = self.root
        for index, part in enumerate(parts):
            current = current / part
            try:
                current.lstat()
                if current.is_symlink():
                    raise ValueError("Home symlinks are not allowed")
                if index < len(parts) - 1 and not current.is_dir():
                    raise ValueError("Home parent must be a directory")
            except FileNotFoundError:
                if index < len(parts) - 1:
                    if not create_parents:
                        raise
                    current.mkdir()
        resolved = current.resolve(strict=False)
        if resolved != self.root and self.root not in resolved.parents:
            raise ValueError("Path escapes home directory")
        return resolved

    def bootstrap(self) -> dict[str, Any]:
        """Idempotently create the Markdown home directory tree and starter files."""
        created_dirs = 0
        created_files = 0
        for rel_dir in REQUIRED_DIRECTORIES:
            target = self._checked(rel_dir, create_parents=True)
            if not target.exists():
                target.mkdir(parents=True, exist_ok=True)
                created_dirs += 1
        for rel_path, content in STARTER_FILES.items():
            target = self._checked(rel_path, create_parents=True)
            if not target.exists():
                self.write_file(rel_path, content)
                created_files += 1
        return {
            "root": str(self.root),
            "createdDirectories": created_dirs,
            "createdFiles": created_files,
        }

    def read_file(self, rel_path: str) -> dict[str, Any]:
        """Read a validated text file from the Markdown home."""
        normalized = self.validate_relative(rel_path)
        self._check_extension(normalized)
        target = self._checked(normalized)
        with target.open("rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
                raise ValueError("File exceeds the 1 MiB limit")
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("File exceeds the 1 MiB limit")
        content = raw.decode("utf-8")
        return {
            "path": normalized,
            "content": content,
            "size": info.st_size,
            "mtimeNs": info.st_mtime_ns,
            "sha256": hashlib.sha256(raw).hexdigest(),
        }

    def write_file(self, rel_path: str, content: str, *, expected_sha256: str | None = None) -> dict[str, Any]:
        """Atomically write a validated text file inside the Markdown home."""
        if not isinstance(content, str):
            raise ValueError("File content must be text")
        data = content.encode("utf-8")
        if len(data) > MAX_BYTES:
            raise ValueError("File exceeds the 1 MiB limit")
        normalized = self.validate_relative(rel_path)
        self._check_extension(normalized)
        target = self._checked(normalized, create_parents=True)
        temporary = target.parent / f".write-{uuid.uuid4()}"
        try:
            with temporary.open("xb") as stream:
                stream.write(data)
            try:
                os.chmod(temporary, 0o600)
            except OSError:
                pass
            with self._write_lock:
                if expected_sha256 is not None:
                    if not target.is_file() or target.stat().st_size > MAX_BYTES:
                        raise ValueError("File changed since reading")
                    current_hash = hashlib.sha256(target.read_bytes()).hexdigest()
                    if current_hash != expected_sha256:
                        raise ValueError("File changed since reading")
                _retry_sharing_violation(lambda: os.replace(temporary, target))
        finally:
            try:
                _retry_sharing_violation(temporary.unlink)
            except FileNotFoundError:
                pass
        return {
            "path": normalized,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }

    def delete_file(self, rel_path: str) -> None:
        """Delete a regular file inside the Markdown home."""
        normalized = self.validate_relative(rel_path)
        self._check_extension(normalized)
        target = self._checked(normalized)
        if not target.is_file() or target.is_symlink():
            raise ValueError("Only regular home files can be deleted")
        _retry_sharing_violation(target.unlink)

    def list_files(self, prefix: str = "", suffix: str = ".md") -> list[dict[str, Any]]:
        """Recursively list regular non-hidden files matching an optional prefix and suffix."""
        clean_prefix = prefix.strip("/")
        if clean_prefix:
            clean_prefix = self.validate_relative(clean_prefix)
            base = self._checked(clean_prefix)
            if not base.exists() or not base.is_dir():
                return []
        else:
            base = self.root
        if suffix and (not isinstance(suffix, str) or not suffix.startswith(".") or suffix.lower() not in ALLOWED_EXTENSIONS):
            raise ValueError("Unsupported file extension filter")
        results: list[dict[str, Any]] = []
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames[:] = sorted(
                d for d in dirnames if not d.startswith(".") and not (Path(dirpath) / d).is_symlink()
            )
            for name in sorted(filenames):
                if name.startswith("."):
                    continue
                candidate = Path(dirpath) / name
                if candidate.is_symlink():
                    continue
                if suffix and candidate.suffix.lower() != suffix.lower():
                    continue
                if candidate.suffix.lower() not in ALLOWED_EXTENSIONS:
                    continue
                try:
                    info = candidate.lstat()
                except OSError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                rel = candidate.relative_to(self.root).as_posix()
                results.append(
                    {
                        "path": rel,
                        "size": info.st_size,
                        "mtimeNs": info.st_mtime_ns,
                    }
                )
        results.sort(key=lambda item: item["path"])
        return results

    def append_daily_note(
        self,
        day_iso: str,
        heading: str,
        body: str,
        source_ref: str = "",
    ) -> dict[str, Any]:
        """Append a dated entry to memory/YYYY-MM-DD.md."""
        if not isinstance(day_iso, str) or not _DAY_PATTERN.fullmatch(day_iso):
            raise ValueError("Day must use YYYY-MM-DD format")
        clean_heading = (heading or "").strip() or "Note"
        clean_body = (body or "").strip()
        if not clean_body:
            raise ValueError("Daily note body is required")
        rel_path = f"memory/{day_iso}.md"
        try:
            existing = self.read_file(rel_path)["content"]
        except FileNotFoundError:
            existing = f"# Daily Notes: {day_iso}\n"
        lines = [f"\n## {clean_heading}\n", clean_body]
        if source_ref.strip():
            lines.append(f"\nSource: {source_ref.strip()}")
        updated = existing.rstrip() + "\n" + "\n".join(lines) + "\n"
        return self.write_file(rel_path, updated)

    def ensure_goal_workspace(
        self,
        slug: str,
        title: str,
        description: str = "",
        status: str = "active",
    ) -> dict[str, Any]:
        """Create workspace/goals/<slug>/ with GOAL.md, files/, hidden_files/, and briefs/."""
        if not isinstance(slug, str) or not _SLUG_PATTERN.fullmatch(slug):
            raise ValueError("Goal slug must use lowercase letters, numbers, and hyphens")
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("Goal title is required")
        clean_status = status if status in ("active", "completed") else "active"
        base_rel = f"workspace/goals/{slug}"
        for sub in ("files", "hidden_files", "briefs"):
            dir_path = self._checked(f"{base_rel}/{sub}", create_parents=True)
            dir_path.mkdir(parents=True, exist_ok=True)
        goal_rel = f"{base_rel}/GOAL.md"
        target = self._checked(goal_rel, create_parents=True)
        created = not target.exists()
        if created:
            body_desc = (description or "").strip() or "Describe the goal outcome, milestones, and constraints."
            content = (
                f"# {clean_title}\n\n"
                f"- Slug: {slug}\n"
                f"- Status: {clean_status}\n\n"
                f"## Description\n\n{body_desc}\n\n"
                "## Progress\n\n"
                "No progress entries yet.\n"
            )
            self.write_file(goal_rel, content)
        return {
            "slug": slug,
            "path": goal_rel,
            "created": created,
            "directories": [f"{base_rel}/files", f"{base_rel}/hidden_files", f"{base_rel}/briefs"],
        }

    def runtime_files(self) -> dict[str, dict[str, Any]]:
        """Return ordered runtime Markdown files with their contents and sizes."""
        result: dict[str, dict[str, Any]] = {}
        for rel_path in RUNTIME_FILE_ORDER:
            try:
                entry = self.read_file(rel_path)
            except FileNotFoundError:
                continue
            result[rel_path] = {
                "path": rel_path,
                "content": entry["content"],
                "size": entry["size"],
                "sha256": entry["sha256"],
            }
        return result

    def layout_summary(self) -> dict[str, Any]:
        """Summarize Markdown file counts and byte sizes across home sections."""
        files = self.list_files(suffix=".md")
        sections: dict[str, dict[str, int]] = {
            section: {"files": 0, "bytes": 0} for section in LAYOUT_SECTIONS
        }
        for entry in files:
            rel = entry["path"]
            if "/" not in rel:
                section = "root"
            else:
                top = rel.split("/", 1)[0]
                section = top if top in sections else "workspace"
            sections[section]["files"] += 1
            sections[section]["bytes"] += int(entry["size"])
        for name, directory in (("skills", self.skills_dir), ("connectors", self.connectors_dir)):
            if directory is not None and directory.is_dir():
                for dirpath, dirnames, filenames in os.walk(directory, followlinks=False):
                    dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                    for filename in filenames:
                        if filename.lower().endswith(".md") and not filename.startswith("."):
                            candidate = Path(dirpath) / filename
                            if not candidate.is_symlink() and candidate.is_file():
                                sections[name]["files"] += 1
                                sections[name]["bytes"] += candidate.stat().st_size
        total_files = sum(item["files"] for item in sections.values())
        total_bytes = sum(item["bytes"] for item in sections.values())
        return {
            "root": str(self.root),
            "sections": sections,
            "totalFiles": total_files,
            "totalBytes": total_bytes,
            "runtimeFiles": list(self.runtime_files().keys()),
        }
