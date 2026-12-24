import json
import os
import tempfile
import unittest
from pathlib import Path

from harness.api.routes import dispatch
from harness.application.runtime import Runtime
from harness.core.config import Config, load_config
from harness.knowledge.markdown_search import MarkdownSearchIndex
from harness.knowledge.memory import mirror_daily_notes, mirror_people_index
from harness.persistence.store import LocalStore
from harness.workspace.home import (
    REQUIRED_DIRECTORIES,
    RUNTIME_FILE_ORDER,
    STARTER_FILES,
    MarkdownHome,
)
from tests.offline_loop import OfflineAsyncCase


class MarkdownHomeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "home"
        self.home = MarkdownHome(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_bootstrap_creates_layout_and_is_idempotent(self):
        first = self.home.bootstrap()
        self.assertEqual(first["createdFiles"], len(STARTER_FILES))
        for rel_dir in REQUIRED_DIRECTORIES:
            self.assertTrue((self.root / rel_dir).is_dir(), rel_dir)
        for rel_path in STARTER_FILES:
            self.assertTrue((self.root / rel_path).is_file(), rel_path)

        custom = "# Custom Soul\n\nPreserve this edit.\n"
        self.home.write_file("SOUL.md", custom)
        second = self.home.bootstrap()
        self.assertEqual(second["createdFiles"], 0)
        self.assertEqual(self.home.read_file("SOUL.md")["content"], custom)

    def test_path_validation_blocks_traversal_reserved_and_disallowed_extensions(self):
        self.home.bootstrap()
        invalid_paths = (
            "",
            "../escape.md",
            "memory/../../escape.md",
            "memory\\note.md",
            "C:/Windows/win.ini",
            ".hidden.md",
            "memory/.secret/note.md",
            "memory/CON.md",
            "memory/note.exe",
            "memory/trailing. ",
            "memory/trailing.",
            "memory/bad\x00name.md",
        )
        for bad in invalid_paths:
            with self.assertRaises(ValueError, msg=bad):
                self.home.write_file(bad, "content")
            with self.assertRaises(ValueError, msg=bad):
                self.home.read_file(bad)

        outside = Path(self.tmp.name) / "outside.md"
        outside.write_text("outside secret", encoding="utf-8")
        link_path = self.root / "memory" / "escape-link.md"
        try:
            os.symlink(outside, link_path)
        except OSError:
            return
        with self.assertRaises(ValueError):
            self.home.read_file("memory/escape-link.md")

    def test_write_read_delete_and_expected_sha256(self):
        self.home.bootstrap()
        written = self.home.write_file("workspace/research_notes/alpha.md", "# Alpha\n\nFirst draft.\n")
        loaded = self.home.read_file("workspace/research_notes/alpha.md")
        self.assertEqual(loaded["sha256"], written["sha256"])
        with self.assertRaises(ValueError):
            self.home.write_file(
                "workspace/research_notes/alpha.md",
                "stale write",
                expected_sha256="0" * 64,
            )
        updated = self.home.write_file(
            "workspace/research_notes/alpha.md",
            "# Alpha\n\nSecond draft.\n",
            expected_sha256=written["sha256"],
        )
        self.assertNotEqual(updated["sha256"], written["sha256"])
        self.home.delete_file("workspace/research_notes/alpha.md")
        with self.assertRaises(FileNotFoundError):
            self.home.read_file("workspace/research_notes/alpha.md")

    def test_append_daily_note_creates_and_appends(self):
        self.home.bootstrap()
        with self.assertRaises(ValueError):
            self.home.append_daily_note("2026-9-1", "Bad", "Invalid date")
        self.home.append_daily_note("2026-12-23", "Morning check", "Reviewed goals.", "message:m1")
        self.home.append_daily_note("2026-12-23", "Afternoon update", "Shipped layout.", "message:m2")
        content = self.home.read_file("memory/2026-12-23.md")["content"]
        self.assertIn("# Daily Notes: 2026-12-23", content)
        self.assertIn("## Morning check", content)
        self.assertIn("Source: message:m1", content)
        self.assertIn("## Afternoon update", content)
        self.assertIn("Source: message:m2", content)

    def test_ensure_goal_workspace_and_idempotence(self):
        self.home.bootstrap()
        with self.assertRaises(ValueError):
            self.home.ensure_goal_workspace("Invalid Slug", "Bad")
        created = self.home.ensure_goal_workspace("launch-site", "Launch Site", "Ship landing page.")
        self.assertTrue(created["created"])
        for sub in ("files", "hidden_files", "briefs"):
            self.assertTrue((self.root / "workspace/goals/launch-site" / sub).is_dir())
        goal_text = self.home.read_file("workspace/goals/launch-site/GOAL.md")["content"]
        self.assertIn("# Launch Site", goal_text)
        self.assertIn("Ship landing page.", goal_text)

        self.home.write_file("workspace/goals/launch-site/GOAL.md", "# Launch Site\n\nEdited.\n")
        again = self.home.ensure_goal_workspace("launch-site", "Launch Site", "Should not overwrite.")
        self.assertFalse(again["created"])
        self.assertIn("Edited.", self.home.read_file("workspace/goals/launch-site/GOAL.md")["content"])

    def test_runtime_files_and_layout_summary_with_optional_bundles(self):
        skills = Path(self.tmp.name) / "skills"
        connectors = Path(self.tmp.name) / "connectors"
        (skills / "alpha").mkdir(parents=True)
        (skills / "alpha" / "SKILL.md").write_text("# Alpha Skill\n", encoding="utf-8")
        (connectors / "mail").mkdir(parents=True)
        (connectors / "mail" / "CONNECTOR.md").write_text("# Mail Connector\n", encoding="utf-8")

        home = MarkdownHome(self.root, skills_dir=skills, connectors_dir=connectors)
        home.bootstrap()
        runtime_files = home.runtime_files()
        self.assertEqual(tuple(runtime_files.keys()), RUNTIME_FILE_ORDER)
        summary = home.layout_summary()
        self.assertEqual(summary["sections"]["skills"]["files"], 1)
        self.assertEqual(summary["sections"]["connectors"]["files"], 1)
        self.assertGreater(summary["totalFiles"], 10)
        self.assertGreater(summary["totalBytes"], 0)


class MarkdownSearchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = MarkdownHome(Path(self.tmp.name) / "home")
        self.home.bootstrap()
        self.store = LocalStore(":memory:")
        self.index = MarkdownSearchIndex(self.store.db, self.home)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_incremental_sync_updates_and_removes(self):
        first = self.index.sync()
        self.assertEqual(first["indexed"], len(STARTER_FILES))
        self.assertEqual(first["unchanged"], 0)

        second = self.index.sync()
        self.assertEqual(second["indexed"], 0)
        self.assertEqual(second["unchanged"], len(STARTER_FILES))

        self.home.write_file("memory/topics/bikes.md", "# Bikes\n\nCarbon gravel bicycle frame maintenance.\n")
        third = self.index.sync()
        self.assertEqual(third["indexed"], 1)
        hits = self.index.search("gravel bicycle")["results"]
        self.assertEqual(hits[0]["path"], "memory/topics/bikes.md")
        self.assertEqual(hits[0]["title"], "Bikes")

        self.home.write_file("memory/topics/bikes.md", "# Bikes\n\nTitanium touring frame upgrade.\n")
        fourth = self.index.sync()
        self.assertEqual(fourth["indexed"], 1)
        self.assertEqual(self.index.search("gravel")["results"], [])
        self.assertEqual(self.index.search("titanium")["results"][0]["path"], "memory/topics/bikes.md")

        self.home.delete_file("memory/topics/bikes.md")
        fifth = self.index.sync()
        self.assertEqual(fifth["removed"], 1)
        self.assertEqual(self.index.search("titanium")["results"], [])

    def test_prefix_filtering_and_safe_fts_operators(self):
        self.home.write_file("memory/people/alex.md", "# Alex\n\nMet Alex regarding telescope optics.\n")
        self.home.write_file("memory_other/note.md", "# Other\n\nTelescope optics unrelated folder.\n")
        self.home.write_file("workspace/goals/astronomy/GOAL.md", "# Astronomy\n\nCalibrate telescope mount.\n")

        people_hits = self.index.search("telescope", prefix="memory/people/")["results"]
        self.assertEqual([h["path"] for h in people_hits], ["memory/people/alex.md"])

        memory_hits = self.index.search("telescope", prefix="memory/")["results"]
        self.assertEqual([h["path"] for h in memory_hits], ["memory/people/alex.md"])

        goal_hits = self.index.search("telescope", prefix="workspace/goals/")["results"]
        self.assertEqual([h["path"] for h in goal_hits], ["workspace/goals/astronomy/GOAL.md"])

        safe = self.index.search('" OR * ( ) : NEAR')
        self.assertEqual(safe["modelCalls"], 0)
        with self.assertRaises(ValueError):
            self.index.search("")

    def test_mirror_helpers_preserve_curated_prose(self):
        self.home.write_file("memory/people/INDEX.md", "# People Index\n\nCurated intro line.\n")
        msg = self.store.add_message("user", "Coordinate with Jordan on launch checklist")
        self.store.save_memory({
            "kind": "person",
            "text": "Jordan - leads launch operations",
            "source": msg["id"],
            "sourceIds": [msg["id"]],
            "provenance": "explicit",
        })
        mirror_people_index(self.store, self.home)
        mirror_people_index(self.store, self.home)
        people_text = self.home.read_file("memory/people/INDEX.md")["content"]
        self.assertIn("Curated intro line.", people_text)
        self.assertEqual(people_text.count("Jordan - leads launch operations"), 1)

        mirror_daily_notes(self.store, self.home)
        mirror_daily_notes(self.store, self.home)
        daily_files = self.home.list_files(prefix="memory", suffix=".md")
        dated = [f for f in daily_files if f["path"].startswith("memory/20")]
        self.assertEqual(len(dated), 1)
        daily_text = self.home.read_file(dated[0]["path"])["content"]
        self.assertEqual(daily_text.count(f"message:{msg['id']}"), 1)


class MarkdownHomeRuntimeAndApiTests(OfflineAsyncCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.config = Config(
            root=self.root,
            data_dir=self.root / ".assistant",
            home_dir=self.root / "custom-home",
            token="t" * 32,
            encryption_secret="e" * 32,
        )
        self.runtime = Runtime(self.config)

    async def asyncTearDown(self):
        await self.runtime.close()
        self.tmp.cleanup()

    async def test_config_home_dir_env_override_and_default(self):
        cfg_default = load_config(self.root)
        self.assertEqual(cfg_default.home_dir, (self.root / ".assistant" / "home").resolve())
        previous = os.environ.get("HARNESS_HOME_DIR")
        os.environ["HARNESS_HOME_DIR"] = "my-home"
        try:
            cfg_override = load_config(self.root)
            self.assertEqual(cfg_override.home_dir, (self.root / "my-home").resolve())
        finally:
            if previous is None:
                os.environ.pop("HARNESS_HOME_DIR", None)
            else:
                os.environ["HARNESS_HOME_DIR"] = previous

    async def test_runtime_operations_and_read_only_gating(self):
        written = await self.runtime.operate(
            "home_files",
            {"action": "write", "path": "memory/topics/solar.md", "content": "# Solar\n\nBattery sizing notes.\n"},
        )
        self.assertEqual(written["path"], "memory/topics/solar.md")

        listed = await self.runtime.operate("home_files", {"action": "list", "prefix": "memory/topics"})
        self.assertEqual([item["path"] for item in listed["files"]], ["memory/topics/solar.md"])

        read_ro = await self.runtime.operate(
            "home_files",
            {"action": "read", "path": "memory/topics/solar.md"},
            read_only=True,
        )
        self.assertIn("Battery sizing", read_ro["content"])

        search_ro = await self.runtime.operate(
            "home_search",
            {"query": "battery sizing", "prefix": "memory/"},
            read_only=True,
        )
        self.assertEqual(search_ro["results"][0]["path"], "memory/topics/solar.md")

        with self.assertRaises(ValueError):
            await self.runtime.operate(
                "home_files",
                {"action": "write", "path": "memory/topics/blocked.md", "content": "nope"},
                read_only=True,
            )

    async def test_http_endpoints_return_layout_search_and_file(self):
        self.runtime.home.write_file("memory/topics/espresso.md", "# Espresso\n\nDial in grinder burr alignment.\n")
        layout_resp = await dispatch(self.runtime, "GET", "/api/home/layout")
        self.assertEqual(layout_resp.status_code, 200)
        layout = json.loads(layout_resp.body)
        self.assertIn("sections", layout)
        self.assertGreater(layout["index"]["files"], 10)

        search_resp = await dispatch(
            self.runtime,
            "GET",
            "/api/home/search",
            query={"q": "grinder burr", "prefix": "memory/", "limit": "5"},
        )
        self.assertEqual(search_resp.status_code, 200)
        found = json.loads(search_resp.body)
        self.assertEqual(found["results"][0]["path"], "memory/topics/espresso.md")

        file_resp = await dispatch(
            self.runtime,
            "GET",
            "/api/home/file",
            query={"path": "memory/topics/espresso.md"},
        )
        self.assertEqual(file_resp.status_code, 200)
        payload = json.loads(file_resp.body)
        self.assertIn("Dial in grinder", payload["content"])

        bad_resp = await dispatch(
            self.runtime,
            "GET",
            "/api/home/file",
            query={"path": "../secret.md"},
        )
        self.assertGreaterEqual(bad_resp.status_code, 400)
