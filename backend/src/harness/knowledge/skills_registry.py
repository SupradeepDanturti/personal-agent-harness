from __future__ import annotations

import os
import re
import shutil
import stat
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import yaml

MAX_BYTES = 1024 * 1024
DEFAULT_BUNDLED_SKILLS_DIR = Path(__file__).resolve().parents[1] / "skills"

_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", re.I)
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n(.*))?\Z", re.S)
_ALLOWED_META_KEYS = {"name", "description", "triggers", "version", "skill_improvement"}


def _retry_sharing_violation(operation):
    """Allow brief Windows file scanner locks without hiding real permission errors."""
    for attempt in range(6):
        try:
            return operation()
        except OSError as error:
            if getattr(error, "winerror", None) not in (32, 33) or attempt == 5:
                raise
            time.sleep(0.02 * (attempt + 1))


def _collapse_line(value: str, limit: int = 120) -> str:
    collapsed = " ".join((value or "").split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: max(0, limit - 3)].rstrip() + "..."


def _atomic_write_text(path: Path, content: str, lock: threading.Lock) -> int:
    data = content.encode("utf-8")
    if len(data) > MAX_BYTES:
        raise ValueError("Document exceeds the 1 MiB limit")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / f".write-{uuid.uuid4()}"
    try:
        with temporary.open("xb") as stream:
            stream.write(data)
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        with lock:
            _retry_sharing_violation(lambda: os.replace(temporary, path))
    finally:
        try:
            _retry_sharing_violation(temporary.unlink)
        except FileNotFoundError:
            pass
    return len(data)


def _read_regular_utf8(path: Path) -> str:
    if path.is_symlink():
        raise ValueError("Symlinks are not allowed in registry directories")
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError("Document must be a regular file within 1 MiB")
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Document exceeds the 1 MiB limit")
    return raw.decode("utf-8")


def _split_frontmatter(raw: str) -> tuple[dict[str, Any], str]:
    if not raw.startswith("---"):
        return {}, raw
    match = _FRONTMATTER_RE.match(raw)
    if not match:
        raise ValueError("Invalid YAML frontmatter block")
    yaml_text, body = match.group(1), match.group(2) or ""
    parsed = _parse_yaml_mapping(yaml_text)
    return parsed, body


def _parse_yaml_mapping(yaml_text: str) -> dict[str, Any]:
    try:
        loaded = yaml.safe_load(yaml_text)
    except yaml.YAMLError as error:
        raise ValueError(f"Invalid YAML metadata: {error}") from None
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise ValueError("YAML metadata must be a mapping")
    return loaded


def validate_entry_name(name: str) -> str:
    """Validate a registry entry name without traversal, separators, or reserved names."""
    if (
        not isinstance(name, str)
        or not _NAME_PATTERN.fullmatch(name)
        or _RESERVED.match(name)
    ):
        raise ValueError("Invalid registry entry name")
    return name


def validate_reference_path(reference: str) -> str:
    """Validate a reference Markdown path confined under references/."""
    if (
        not isinstance(reference, str)
        or not reference
        or len(reference) > 240
        or re.search(r"[\\:\x00-\x1f]", reference)
    ):
        raise ValueError("Invalid reference path")
    normalized = reference.removeprefix("references/")
    if not normalized or normalized.startswith("/"):
        raise ValueError("Invalid reference path")
    pieces = normalized.split("/")
    if any(
        not p or p.startswith(".") or p.endswith(".") or p.endswith(" ") or _RESERVED.match(p)
        for p in pieces
    ):
        raise ValueError("Hidden, reserved, or traversing reference paths are not allowed")
    rel = "/".join(pieces)
    if Path(rel).suffix.lower() != ".md":
        raise ValueError("Reference files must use the .md extension")
    return rel


def validate_metadata(raw: dict[str, Any], expected_name: str) -> dict[str, Any]:
    """Validate and normalize skill/connector metadata."""
    if not isinstance(raw, dict):
        raise ValueError("Metadata must be a mapping")
    unknown = set(raw) - _ALLOWED_META_KEYS
    if unknown:
        raise ValueError(f"Unsupported metadata field(s): {', '.join(sorted(unknown))}")

    meta_name = raw.get("name", expected_name)
    if not isinstance(meta_name, str) or not meta_name:
        raise ValueError("Metadata name must be a non-empty string")
    validate_entry_name(meta_name)
    if meta_name != expected_name:
        raise ValueError("Metadata name must match the entry directory name")

    description = raw.get("description", "")
    if not isinstance(description, str):
        raise ValueError("Metadata description must be a string")

    raw_triggers = raw.get("triggers", [])
    if raw_triggers is None:
        triggers: list[str] = []
    elif isinstance(raw_triggers, list) and all(isinstance(t, str) and t.strip() for t in raw_triggers):
        triggers = [t.strip() for t in raw_triggers]
    else:
        raise ValueError("Metadata triggers must be a list of non-empty strings")

    raw_version = raw.get("version", "1.0.0")
    if isinstance(raw_version, bool):
        raise ValueError("Metadata version must be a string")
    if isinstance(raw_version, (int, float)):
        version = str(raw_version)
    elif isinstance(raw_version, str) and raw_version.strip():
        version = raw_version.strip()
    else:
        raise ValueError("Metadata version must be a non-empty string")

    raw_improvement = raw.get("skill_improvement", {})
    if raw_improvement is None:
        managed = False
    elif isinstance(raw_improvement, dict):
        if "managed" in raw_improvement and not isinstance(raw_improvement["managed"], bool):
            raise ValueError("skill_improvement.managed must be a boolean")
        extra_keys = set(raw_improvement) - {"managed"}
        if extra_keys:
            raise ValueError(f"Unsupported skill_improvement field(s): {', '.join(sorted(extra_keys))}")
        managed = bool(raw_improvement.get("managed", False))
    else:
        raise ValueError("skill_improvement must be a mapping")

    return {
        "name": meta_name,
        "description": description.strip(),
        "triggers": triggers,
        "version": version,
        "skill_improvement": {"managed": managed},
    }


def _check_no_symlink_chain(root: Path, relative_parts: list[str]) -> Path:
    current = root
    for part in relative_parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Symlinks are not allowed in registry directories")
    resolved = current.resolve(strict=False)
    root_resolved = root.resolve(strict=False)
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise ValueError("Path escapes registry directory")
    return resolved


class _DocumentRegistry:
    """Base registry for read-only bundled entries merged with writable custom entries."""

    item_label: str = "entry"
    doc_filename: str = "SKILL.md"
    meta_filename: str = "skill.yaml"
    custom_rel_dir: str = "workspace/custom-skills"

    def __init__(
        self,
        home_dir: Path | str | None = None,
        *,
        bundled_dir: Path | str | None = None,
        custom_dir: Path | str | None = None,
    ):
        self.bundled_dir = Path(bundled_dir).resolve(strict=False) if bundled_dir is not None else None
        if custom_dir is not None:
            self.custom_dir: Path | None = Path(custom_dir).resolve(strict=False)
        elif home_dir is not None:
            self.custom_dir = (Path(home_dir) / self.custom_rel_dir).resolve(strict=False)
        else:
            self.custom_dir = None
        self._write_lock = threading.Lock()

    def _scan_dir(self, base: Path | None, origin: str) -> dict[str, dict[str, Any]]:
        entries: dict[str, dict[str, Any]] = {}
        if base is None or not base.exists() or not base.is_dir():
            return entries
        for child in sorted(base.iterdir(), key=lambda p: p.name):
            if child.name.startswith(".") or child.is_symlink() or not child.is_dir():
                continue
            name = validate_entry_name(child.name)
            doc_path = child / self.doc_filename
            if not doc_path.exists():
                continue
            entries[name] = self._load_summary_from_dir(child, name, origin)
        return entries

    def _list_references(self, entry_dir: Path) -> list[str]:
        refs_dir = entry_dir / "references"
        if not refs_dir.exists() or refs_dir.is_symlink() or not refs_dir.is_dir():
            return []
        refs: list[str] = []
        for dirpath, dirnames, filenames in os.walk(refs_dir, followlinks=False):
            dirnames[:] = sorted(
                d for d in dirnames if not d.startswith(".") and not (Path(dirpath) / d).is_symlink()
            )
            for filename in sorted(filenames):
                if filename.startswith(".") or Path(filename).suffix.lower() != ".md":
                    continue
                candidate = Path(dirpath) / filename
                if candidate.is_symlink() or not candidate.is_file():
                    continue
                rel = candidate.relative_to(refs_dir).as_posix()
                refs.append(rel)
        refs.sort()
        return refs

    def _parse_entry_files(self, entry_dir: Path, name: str) -> tuple[dict[str, Any], str]:
        doc_path = _check_no_symlink_chain(entry_dir, [self.doc_filename])
        raw_doc = _read_regular_utf8(doc_path)
        front_meta, body = _split_frontmatter(raw_doc)
        sidecar_meta: dict[str, Any] = {}
        meta_path = _check_no_symlink_chain(entry_dir, [self.meta_filename])
        if meta_path.exists():
            sidecar_meta = _parse_yaml_mapping(_read_regular_utf8(meta_path))
        merged: dict[str, Any] = {**front_meta, **sidecar_meta}
        if "skill_improvement" in front_meta and "skill_improvement" in sidecar_meta:
            if not isinstance(front_meta["skill_improvement"], dict) or not isinstance(sidecar_meta["skill_improvement"], dict):
                raise ValueError("skill_improvement must be a mapping")
            merged["skill_improvement"] = {
                **front_meta["skill_improvement"],
                **sidecar_meta["skill_improvement"],
            }
        metadata = validate_metadata(merged, name)
        return metadata, body

    def _load_summary_from_dir(self, entry_dir: Path, name: str, origin: str) -> dict[str, Any]:
        metadata, _ = self._parse_entry_files(entry_dir, name)
        managed = bool(metadata["skill_improvement"]["managed"])
        return {
            **metadata,
            "origin": origin,
            "readOnly": origin == "bundled",
            "managed": managed,
            "references": self._list_references(entry_dir),
        }

    def _resolve_entry_dir(self, name: str) -> tuple[Path, str]:
        valid = validate_entry_name(name)
        if self.bundled_dir is not None and self.bundled_dir.is_dir():
            candidate = _check_no_symlink_chain(self.bundled_dir, [valid])
            if candidate.is_dir() and (candidate / self.doc_filename).exists():
                return candidate, "bundled"
        if self.custom_dir is not None and self.custom_dir.is_dir():
            candidate = _check_no_symlink_chain(self.custom_dir, [valid])
            if candidate.is_dir() and (candidate / self.doc_filename).exists():
                return candidate, "custom"
        raise FileNotFoundError(f"{self.item_label} not found: {valid}")

    def _is_bundled(self, name: str) -> bool:
        if self.bundled_dir is None or not self.bundled_dir.is_dir():
            return False
        candidate = _check_no_symlink_chain(self.bundled_dir, [name])
        return candidate.is_dir() and (candidate / self.doc_filename).exists()

    def list_entries(self) -> list[dict[str, Any]]:
        """Return merged bundled and custom entries with bundled precedence."""
        merged = self._scan_dir(self.custom_dir, "custom")
        bundled = self._scan_dir(self.bundled_dir, "bundled")
        merged.update(bundled)
        return [merged[key] for key in sorted(merged)]

    def catalog_entries(self, max_description_chars: int = 120) -> list[dict[str, Any]]:
        """Return compact catalog metadata suitable for developer prompt context or API views."""
        return [
            {
                "name": entry["name"],
                "description": _collapse_line(entry["description"], max_description_chars),
                "origin": entry["origin"],
                "managed": entry["managed"],
                "readOnly": entry["readOnly"],
                "version": entry["version"],
                "triggers": list(entry["triggers"]),
                "references": list(entry["references"]),
            }
            for entry in self.list_entries()
        ]

    def catalog(self, max_description_chars: int = 120) -> str:
        """Emit a compact one-line-per-entry Markdown catalog for per-turn instructions."""
        lines: list[str] = []
        for entry in self.catalog_entries(max_description_chars=max_description_chars):
            flags = [entry["origin"]]
            if entry["managed"]:
                flags.append("managed")
            desc = entry["description"] or "No description."
            lines.append(f"- {entry['name']} [{', '.join(flags)}] — {desc}")
        return "\n".join(lines)

    def load(self, name: str, reference: str | None = None) -> dict[str, Any]:
        """Load the full document or a specific reference Markdown file on demand."""
        entry_dir, origin = self._resolve_entry_dir(name)
        valid_name = validate_entry_name(name)
        metadata, body = self._parse_entry_files(entry_dir, valid_name)
        managed = bool(metadata["skill_improvement"]["managed"])
        references = self._list_references(entry_dir)
        base_payload: dict[str, Any] = {
            **metadata,
            "origin": origin,
            "readOnly": origin == "bundled",
            "managed": managed,
            "references": references,
        }
        if reference is None:
            return {
                **base_payload,
                "document": self.doc_filename,
                "content": body,
            }
        rel_ref = validate_reference_path(reference)
        ref_path = _check_no_symlink_chain(entry_dir, ["references", *rel_ref.split("/")])
        if not ref_path.exists() or not ref_path.is_file():
            raise FileNotFoundError(f"Reference not found: {rel_ref}")
        return {
            **base_payload,
            "reference": rel_ref,
            "content": _read_regular_utf8(ref_path),
        }

    def save_custom(
        self,
        name: str,
        content: str,
        *,
        description: str = "",
        triggers: list[str] | None = None,
        version: str = "1.0.0",
        managed: bool = False,
        metadata: dict[str, Any] | None = None,
        references: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Create or update a writable custom entry; bundled entries are strictly read-only."""
        if self.custom_dir is None:
            raise ValueError(f"Custom {self.item_label.lower()} directory is not configured")
        valid_name = validate_entry_name(name)
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Document content must be non-empty text")
        if self._is_bundled(valid_name):
            raise ValueError(f"Bundled {self.item_label.lower()} '{valid_name}' is read-only and cannot be overwritten")

        raw_meta: dict[str, Any] = {}
        if metadata is not None:
            if not isinstance(metadata, dict):
                raise ValueError("Metadata must be a mapping")
            raw_meta.update(metadata)
        raw_meta.setdefault("name", valid_name)
        if description or "description" not in raw_meta:
            raw_meta["description"] = description
        if triggers is not None or "triggers" not in raw_meta:
            raw_meta["triggers"] = [] if triggers is None else triggers
        if version != "1.0.0" or "version" not in raw_meta:
            raw_meta["version"] = version
        if managed or "skill_improvement" not in raw_meta:
            existing_si = raw_meta.get("skill_improvement")
            if existing_si is None:
                raw_meta["skill_improvement"] = {"managed": bool(managed)}
            elif isinstance(existing_si, dict):
                raw_meta["skill_improvement"] = {**existing_si, "managed": bool(managed) if managed else existing_si.get("managed", False)}
            else:
                raise ValueError("skill_improvement must be a mapping")

        validated_meta = validate_metadata(raw_meta, valid_name)
        validated_refs: dict[str, str] = {}
        if references is not None:
            if not isinstance(references, dict):
                raise ValueError("References must be a mapping of relative path to Markdown content")
            for ref_name, ref_content in references.items():
                clean_ref = validate_reference_path(ref_name)
                if not isinstance(ref_content, str):
                    raise ValueError("Reference content must be text")
                if len(ref_content.encode("utf-8")) > MAX_BYTES:
                    raise ValueError("Reference file exceeds the 1 MiB limit")
                validated_refs[clean_ref] = ref_content

        front_meta, _ = _split_frontmatter(content)
        if front_meta:
            validate_metadata({**validated_meta, **front_meta}, valid_name)

        self.custom_dir.mkdir(parents=True, exist_ok=True)
        entry_dir = _check_no_symlink_chain(self.custom_dir, [valid_name])
        entry_dir.mkdir(parents=True, exist_ok=True)

        yaml_text = yaml.safe_dump(validated_meta, sort_keys=False, allow_unicode=True)
        doc_path = _check_no_symlink_chain(entry_dir, [self.doc_filename])
        meta_path = _check_no_symlink_chain(entry_dir, [self.meta_filename])
        _atomic_write_text(doc_path, content, self._write_lock)
        _atomic_write_text(meta_path, yaml_text, self._write_lock)

        for rel_ref, ref_content in validated_refs.items():
            ref_path = _check_no_symlink_chain(entry_dir, ["references", *rel_ref.split("/")])
            _atomic_write_text(ref_path, ref_content, self._write_lock)

        summary = self._load_summary_from_dir(entry_dir, valid_name, "custom")
        return {
            **summary,
            "path": f"{self.custom_rel_dir}/{valid_name}/{self.doc_filename}",
        }

    def delete_custom(self, name: str) -> dict[str, Any]:
        """Delete a writable custom entry; bundled entries are strictly read-only."""
        if self.custom_dir is None:
            raise ValueError(f"Custom {self.item_label.lower()} directory is not configured")
        valid_name = validate_entry_name(name)
        if self._is_bundled(valid_name):
            raise ValueError(f"Bundled {self.item_label.lower()} '{valid_name}' is read-only and cannot be deleted")
        entry_dir = _check_no_symlink_chain(self.custom_dir, [valid_name])
        if not entry_dir.exists() or not entry_dir.is_dir():
            raise FileNotFoundError(f"{self.item_label} not found: {valid_name}")
        _retry_sharing_violation(lambda: shutil.rmtree(entry_dir))
        return {"deleted": True, "name": valid_name, "origin": "custom"}


class SkillsRegistry(_DocumentRegistry):
    """On-demand registry for bundled and custom skills."""

    item_label = "Skill"
    doc_filename = "SKILL.md"
    meta_filename = "skill.yaml"
    custom_rel_dir = "workspace/custom-skills"

    def __init__(
        self,
        home_dir: Path | str | None = None,
        *,
        bundled_dir: Path | str | None = DEFAULT_BUNDLED_SKILLS_DIR,
        custom_dir: Path | str | None = None,
    ):
        super().__init__(home_dir, bundled_dir=bundled_dir, custom_dir=custom_dir)
