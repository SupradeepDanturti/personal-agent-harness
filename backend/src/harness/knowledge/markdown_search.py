from __future__ import annotations

import re
import time
from typing import Any

from harness.workspace.home import MarkdownHome


def _extract_title(path: str, content: str) -> str:
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip()
            if title:
                return title[:160]
    return path


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class MarkdownSearchIndex:
    """Incremental SQLite FTS5 keyword index over plain Markdown files in MarkdownHome."""

    def __init__(self, db: Any, home: MarkdownHome):
        self.db = db
        self.home = home
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS markdown_files(
                path TEXT PRIMARY KEY,
                mtime_ns INTEGER NOT NULL,
                size INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                title TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            )"""
        )
        self.db.execute(
            """CREATE VIRTUAL TABLE IF NOT EXISTS markdown_index
                USING fts5(path UNINDEXED, title, content, tokenize='unicode61')"""
        )

    def sync(self) -> dict[str, int]:
        """Incrementally index new/modified Markdown files and remove deleted entries."""
        entries = self.home.list_files(suffix=".md")
        existing_rows = {
            row["path"]: row
            for row in self.db.execute(
                "SELECT path, mtime_ns, size, sha256, title FROM markdown_files"
            ).fetchall()
        }
        seen: set[str] = set()
        indexed = 0
        unchanged = 0
        removed = 0
        now_ms = int(time.time() * 1000)

        for entry in entries:
            path = entry["path"]
            seen.add(path)
            previous = existing_rows.get(path)
            if (
                previous is not None
                and int(previous["mtime_ns"]) == int(entry["mtimeNs"])
                and int(previous["size"]) == int(entry["size"])
            ):
                unchanged += 1
                continue
            try:
                loaded = self.home.read_file(path)
            except (FileNotFoundError, ValueError, UnicodeDecodeError):
                continue
            if previous is not None and previous["sha256"] == loaded["sha256"]:
                self.db.execute(
                    "UPDATE markdown_files SET mtime_ns=?, size=?, updated_at=? WHERE path=?",
                    (loaded["mtimeNs"], loaded["size"], now_ms, path),
                )
                unchanged += 1
                continue
            title = _extract_title(path, loaded["content"])
            self.db.execute("DELETE FROM markdown_index WHERE path=?", (path,))
            self.db.execute(
                "INSERT INTO markdown_index(path, title, content) VALUES (?,?,?)",
                (path, title, loaded["content"]),
            )
            self.db.execute(
                """INSERT INTO markdown_files(path, mtime_ns, size, sha256, title, updated_at)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(path) DO UPDATE SET
                     mtime_ns=excluded.mtime_ns,
                     size=excluded.size,
                     sha256=excluded.sha256,
                     title=excluded.title,
                     updated_at=excluded.updated_at""",
                (path, loaded["mtimeNs"], loaded["size"], loaded["sha256"], title, now_ms),
            )
            indexed += 1

        stale_paths = [path for path in existing_rows if path not in seen]
        for path in stale_paths:
            self.db.execute("DELETE FROM markdown_index WHERE path=?", (path,))
            self.db.execute("DELETE FROM markdown_files WHERE path=?", (path,))
            removed += 1

        self.db.commit()
        return {
            "indexed": indexed,
            "unchanged": unchanged,
            "removed": removed,
            "total": len(seen),
        }

    def stats(self) -> dict[str, int]:
        """Return total indexed Markdown file count and byte size."""
        row = self.db.execute(
            "SELECT COUNT(*) AS files, COALESCE(SUM(size), 0) AS bytes FROM markdown_files"
        ).fetchone()
        return {"files": int(row["files"]), "bytes": int(row["bytes"])}

    def search(self, query: str, *, prefix: str = "", limit: int = 10) -> dict[str, Any]:
        """Sync index and perform BM25-ranked keyword search with optional path prefix filtering."""
        if not isinstance(query, str) or not query.strip() or len(query) > 1000:
            raise ValueError("Query must have 1-1000 characters")
        raw_prefix = (prefix or "").strip().lstrip("/")
        trailing_slash = raw_prefix.endswith("/")
        clean_prefix = raw_prefix.rstrip("/")
        if clean_prefix:
            clean_prefix = self.home.validate_relative(clean_prefix)
            match_prefix = clean_prefix + ("/" if trailing_slash else "")
        else:
            match_prefix = ""
        bounded_limit = max(1, min(50, int(limit)))
        self.sync()
        terms = list(
            dict.fromkeys(
                token.lower()
                for token in re.findall(r"\w+", query, re.UNICODE)
                if len(token) > 1
            )
        )[:30]
        if not terms:
            return {"results": [], "prefix": match_prefix, "modelCalls": 0}
        expression = " OR ".join('"' + term + '"' for term in terms)
        if match_prefix:
            like_pattern = _escape_like(match_prefix) + "%"
            rows = self.db.execute(
                """SELECT i.path, i.title, f.size,
                          snippet(markdown_index, 2, '[', ']', ' ... ', 32) AS excerpt
                   FROM markdown_index i
                   JOIN markdown_files f ON f.path = i.path
                   WHERE markdown_index MATCH ? AND i.path LIKE ? ESCAPE '\\'
                   ORDER BY bm25(markdown_index), i.path ASC
                   LIMIT ?""",
                (expression, like_pattern, bounded_limit),
            ).fetchall()
        else:
            rows = self.db.execute(
                """SELECT i.path, i.title, f.size,
                          snippet(markdown_index, 2, '[', ']', ' ... ', 32) AS excerpt
                   FROM markdown_index i
                   JOIN markdown_files f ON f.path = i.path
                   WHERE markdown_index MATCH ?
                   ORDER BY bm25(markdown_index), i.path ASC
                   LIMIT ?""",
                (expression, bounded_limit),
            ).fetchall()
        return {
            "results": [
                {
                    "path": row["path"],
                    "title": row["title"],
                    "excerpt": row["excerpt"][:600],
                    "size": int(row["size"]),
                }
                for row in rows
            ],
            "prefix": match_prefix,
            "modelCalls": 0,
        }
