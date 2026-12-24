import json
import os
import tempfile
import unittest
from pathlib import Path

import yaml

from harness.api.routes import dispatch
from harness.application.runtime import Runtime
from harness.core.config import Config
from harness.knowledge.connectors_registry import (
    DEFAULT_BUNDLED_CONNECTORS_DIR,
    ConnectorsRegistry,
)
from harness.knowledge.skills_registry import (
    DEFAULT_BUNDLED_SKILLS_DIR,
    SkillsRegistry,
)
from tests.offline_loop import OfflineAsyncCase


class SkillsAndConnectorsRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home_dir = self.root / "home"
        self.bundled_skills = self.root / "bundled-skills"
        self.bundled_connectors = self.root / "bundled-connectors"
        self._seed_entry(
            self.bundled_skills,
            "SKILL.md",
            "skill.yaml",
            "alpha",
            "---\nname: alpha\ndescription: Frontmatter description\n---\n# Alpha Skill\n\nBundled instructions.\n",
            {
                "name": "alpha",
                "description": "Bundled alpha skill summary.",
                "triggers": ["alpha", "run alpha"],
                "version": "1.2.0",
                "skill_improvement": {"managed": False},
            },
            {"guide.md": "# Alpha Guide\n\nOn-demand reference text.\n"},
        )
        self._seed_entry(
            self.bundled_connectors,
            "CONNECTOR.md",
            "connector.yaml",
            "beta_feed",
            "# Beta Feed\n\nBundled connector doc.\n",
            {
                "name": "beta_feed",
                "description": "Read items from Beta Feed.",
                "triggers": ["beta"],
                "version": "2.0.0",
                "skill_improvement": {"managed": False},
            },
            {"filters.md": "# Filter Syntax\n\nUse tag:<name>.\n"},
        )
        self.skills = SkillsRegistry(self.home_dir, bundled_dir=self.bundled_skills)
        self.connectors = ConnectorsRegistry(self.home_dir, bundled_dir=self.bundled_connectors)

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _seed_entry(base, doc_file, meta_file, name, doc_text, meta, refs=None):
        entry_dir = base / name
        entry_dir.mkdir(parents=True, exist_ok=True)
        (entry_dir / doc_file).write_text(doc_text, encoding="utf-8")
        (entry_dir / meta_file).write_text(
            yaml.safe_dump(meta, sort_keys=False),
            encoding="utf-8",
        )
        if refs:
            refs_dir = entry_dir / "references"
            refs_dir.mkdir(parents=True, exist_ok=True)
            for rel, body in refs.items():
                target = refs_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(body, encoding="utf-8")

    def test_starter_bundled_entries_load_cleanly(self):
        skills = SkillsRegistry(self.home_dir, bundled_dir=DEFAULT_BUNDLED_SKILLS_DIR)
        skill_names = {entry["name"] for entry in skills.list_entries()}
        self.assertIn("research_brief", skill_names)
        self.assertIn("meeting_notes", skill_names)
        brief = skills.load("research_brief")
        self.assertEqual(brief["origin"], "bundled")
        self.assertTrue(brief["readOnly"])
        self.assertIn("output_template.md", brief["references"])
        template = skills.load("research_brief", "output_template.md")
        self.assertIn("## Open Questions", template["content"])

        connectors = ConnectorsRegistry(self.home_dir, bundled_dir=DEFAULT_BUNDLED_CONNECTORS_DIR)
        connector_names = {entry["name"] for entry in connectors.list_entries()}
        self.assertIn("local_calendar", connector_names)
        self.assertIn("mail_digest", connector_names)
        digest = connectors.load("mail_digest")
        self.assertEqual(digest["origin"], "bundled")
        self.assertTrue(digest["readOnly"])
        self.assertIn("digest_format.md", digest["references"])
        ref = connectors.load("mail_digest", "references/digest_format.md")
        self.assertIn("## Urgent", ref["content"])

    def test_merge_and_bundled_precedence(self):
        self._seed_entry(
            self.home_dir / "workspace" / "custom-skills",
            "SKILL.md",
            "skill.yaml",
            "alpha",
            "# Spoofed Alpha\n\nShould not shadow bundled.\n",
            {"name": "alpha", "description": "Spoofed custom description.", "version": "9.9.9"},
        )
        self.skills.save_custom(
            "custom_note",
            "# Custom Note\n\nTailored workflow details.\n",
            description="Write tailored notes.",
            triggers=["custom note"],
            version="0.3.0",
            managed=True,
            references={"checklist.md": "# Checklist\n\nCheck sources.\n"},
        )
        merged = {entry["name"]: entry for entry in self.skills.list_entries()}
        self.assertEqual(set(merged), {"alpha", "custom_note"})
        self.assertEqual(merged["alpha"]["origin"], "bundled")
        self.assertTrue(merged["alpha"]["readOnly"])
        self.assertEqual(merged["alpha"]["description"], "Bundled alpha skill summary.")
        self.assertEqual(merged["custom_note"]["origin"], "custom")
        self.assertFalse(merged["custom_note"]["readOnly"])
        self.assertTrue(merged["custom_note"]["managed"])
        loaded_alpha = self.skills.load("alpha")
        self.assertEqual(loaded_alpha["origin"], "bundled")
        self.assertIn("Bundled instructions.", loaded_alpha["content"])
        self.assertNotIn("Frontmatter description", loaded_alpha["content"])

    def test_managed_flag_yaml_round_trip(self):
        saved = self.skills.save_custom(
            "managed_helper",
            "# Managed Helper\n\nBody text.\n",
            description="Improved automatically.",
            triggers=["helper"],
            version="1.1.0",
            managed=True,
        )
        self.assertTrue(saved["managed"])
        self.assertEqual(saved["skill_improvement"], {"managed": True})
        yaml_path = self.home_dir / "workspace" / "custom-skills" / "managed_helper" / "skill.yaml"
        raw_yaml = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        self.assertEqual(raw_yaml["skill_improvement"], {"managed": True})
        self.assertEqual(raw_yaml["version"], "1.1.0")
        reloaded = SkillsRegistry(self.home_dir, bundled_dir=self.bundled_skills).load("managed_helper")
        self.assertTrue(reloaded["managed"])
        self.assertEqual(reloaded["skill_improvement"], {"managed": True})

        conn_saved = self.connectors.save_custom(
            "custom_api",
            "# Custom API\n\nConnector notes.\n",
            metadata={
                "description": "Custom API docs.",
                "triggers": ["api"],
                "version": "0.2.0",
                "skill_improvement": {"managed": True},
            },
        )
        self.assertTrue(conn_saved["managed"])
        conn_yaml = self.home_dir / "workspace" / "custom-connectors" / "custom_api" / "connector.yaml"
        parsed_conn = yaml.safe_load(conn_yaml.read_text(encoding="utf-8"))
        self.assertEqual(parsed_conn["skill_improvement"], {"managed": True})

    def test_bundled_entries_are_read_only(self):
        with self.assertRaises(ValueError):
            self.skills.save_custom("alpha", "# Overwrite Attempt\n", description="bad")
        with self.assertRaises(ValueError):
            self.skills.delete_custom("alpha")
        self.assertIn("Bundled instructions.", self.skills.load("alpha")["content"])

        with self.assertRaises(ValueError):
            self.connectors.save_custom("beta_feed", "# Overwrite Attempt\n", description="bad")
        with self.assertRaises(ValueError):
            self.connectors.delete_custom("beta_feed")
        self.assertIn("Bundled connector doc.", self.connectors.load("beta_feed")["content"])

        self.skills.save_custom("temp_skill", "# Temp\n", description="Delete me.")
        deleted = self.skills.delete_custom("temp_skill")
        self.assertTrue(deleted["deleted"])
        with self.assertRaises(FileNotFoundError):
            self.skills.load("temp_skill")
        with self.assertRaises(FileNotFoundError):
            self.skills.delete_custom("temp_skill")

    def test_compact_catalog_and_on_demand_reference_loading(self):
        self.skills.save_custom(
            "verbose_custom",
            "# Verbose\n\n" + ("Detailed paragraph. " * 40),
            description="A" * 180,
            managed=True,
            references={"deep.md": "# Deep Ref\n\nONLY_ON_DEMAND_SENTINEL\n"},
        )
        catalog_text = self.skills.catalog(max_description_chars=80)
        lines = catalog_text.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("- alpha [bundled] — "))
        self.assertTrue(lines[1].startswith("- verbose_custom [custom, managed] — "))
        self.assertNotIn("Detailed paragraph.", catalog_text)
        self.assertNotIn("ONLY_ON_DEMAND_SENTINEL", catalog_text)
        self.assertNotIn("On-demand reference text.", catalog_text)

        ref = self.skills.load("verbose_custom", "deep.md")
        self.assertIn("ONLY_ON_DEMAND_SENTINEL", ref["content"])
        bundled_ref = self.connectors.load("beta_feed", "references/filters.md")
        self.assertIn("Use tag:<name>.", bundled_ref["content"])
        with self.assertRaises(FileNotFoundError):
            self.connectors.load("beta_feed", "missing.md")

    def test_traversal_symlink_and_invalid_yaml_rejected(self):
        for bad_name in ("", "../escape", "a/b", ".hidden", "CON", "bad name", "bad\\name"):
            with self.assertRaises(ValueError, msg=bad_name):
                self.skills.load(bad_name)
            with self.assertRaises(ValueError, msg=bad_name):
                self.skills.save_custom(bad_name, "# Bad\n")
        for bad_ref in ("", "../SKILL.md", "references/../../secret.md", "note.txt", ".secret.md", "a\\b.md", "CON.md"):
            with self.assertRaises(ValueError, msg=bad_ref):
                self.skills.load("alpha", bad_ref)

        broken_dir = self.home_dir / "workspace" / "custom-skills" / "broken_yaml"
        broken_dir.mkdir(parents=True, exist_ok=True)
        (broken_dir / "SKILL.md").write_text("# Broken\n", encoding="utf-8")
        (broken_dir / "skill.yaml").write_text("triggers: [unclosed\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.skills.load("broken_yaml")
        with self.assertRaises(ValueError):
            self.skills.list_entries()
        (broken_dir / "skill.yaml").write_text("skill_improvement:\n  managed: 'yes'\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.skills.load("broken_yaml")
        (broken_dir / "skill.yaml").write_text("name: wrong_name\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.skills.load("broken_yaml")
        (broken_dir / "skill.yaml").write_text("- not-a-mapping\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.skills.load("broken_yaml")
        (broken_dir / "skill.yaml").write_text("unknown_field: 1\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.skills.load("broken_yaml")
        with self.assertRaises(ValueError):
            self.skills.save_custom("bad_front", "---\nunclosed: [1, 2\n---\n# Bad\n")

        outside = self.root / "outside.md"
        outside.write_text("secret outside", encoding="utf-8")
        link_path = self.bundled_skills / "alpha" / "references" / "escape.md"
        try:
            os.symlink(outside, link_path)
        except OSError:
            return
        with self.assertRaises(ValueError):
            self.skills.load("alpha", "escape.md")


class SkillsConnectorsRuntimeTests(OfflineAsyncCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        config = Config(
            root=root,
            data_dir=root / ".assistant",
            home_dir=root / "home",
            token="t" * 32,
            encryption_secret="e" * 32,
        )
        self.runtime = Runtime(config)

    async def asyncTearDown(self):
        await self.runtime.close()
        self.tmp.cleanup()

    async def test_runtime_operations_and_read_only_gating(self):
        catalog_ro = await self.runtime.operate("skills_registry", {"action": "catalog"}, read_only=True)
        self.assertIn("research_brief [bundled]", catalog_ro["catalog"])
        self.assertIn("meeting_notes [bundled]", catalog_ro["catalog"])

        doc_ro = await self.runtime.operate(
            "connectors_registry",
            {"action": "read", "name": "local_calendar", "reference": "query_examples.md"},
            read_only=True,
        )
        self.assertIn("calendar_read", doc_ro["content"])

        listed_ro = await self.runtime.operate("skills_registry", {"action": "list"}, read_only=True)
        self.assertGreaterEqual(len(listed_ro["entries"]), 2)

        with self.assertRaises(ValueError):
            await self.runtime.operate(
                "skills_registry",
                {"action": "save", "name": "blocked_skill", "content": "# Nope\n"},
                read_only=True,
            )
        with self.assertRaises(ValueError):
            await self.runtime.operate(
                "connectors_registry",
                {"action": "delete", "name": "local_calendar"},
                read_only=True,
            )

        with self.assertRaises(ValueError):
            await self.runtime.operate(
                "skills_registry",
                {"action": "save", "name": "bad_flag", "content": "# Bad\n", "managed": "false"},
            )

        saved = await self.runtime.operate(
            "skills_registry",
            {
                "action": "save",
                "name": "daily_triage",
                "content": "# Daily Triage\n\nRank urgent items first.\n",
                "description": "Prioritize daily tasks.",
                "triggers": ["triage"],
                "version": "1.0.1",
                "managed": True,
                "references": {"rules.md": "# Rules\n\nDo not drop blockers.\n"},
            },
        )
        self.assertEqual(saved["origin"], "custom")
        self.assertTrue(saved["managed"])
        loaded = await self.runtime.operate(
            "skills_registry",
            {"action": "read", "name": "daily_triage", "reference": "rules.md"},
            read_only=True,
        )
        self.assertIn("Do not drop blockers.", loaded["content"])

        with self.assertRaises(ValueError):
            await self.runtime.operate(
                "skills_registry",
                {"action": "save", "name": "research_brief", "content": "# Shadow\n"},
            )

        deleted = await self.runtime.operate("skills_registry", {"action": "delete", "name": "daily_triage"})
        self.assertTrue(deleted["deleted"])

    async def test_http_routes(self):
        self.runtime.connectors_registry.save_custom(
            "team_notes",
            "# Team Notes\n\nRead team docs safely.\n",
            description="Custom team notes connector.",
            managed=True,
            references={"schema.md": "# Schema\n\nFields: title, body.\n"},
        )

        skills_cat_resp = await dispatch(self.runtime, "GET", "/api/skills/catalog")
        self.assertEqual(skills_cat_resp.status_code, 200)
        skills_cat = json.loads(skills_cat_resp.body)
        self.assertIn("research_brief [bundled]", skills_cat["catalog"])
        self.assertTrue(any(e["name"] == "meeting_notes" for e in skills_cat["entries"]))

        conn_cat_resp = await dispatch(self.runtime, "GET", "/api/connectors/catalog")
        self.assertEqual(conn_cat_resp.status_code, 200)
        conn_cat = json.loads(conn_cat_resp.body)
        self.assertIn("team_notes [custom, managed]", conn_cat["catalog"])
        self.assertIn("local_calendar [bundled]", conn_cat["catalog"])

        skill_doc_resp = await dispatch(self.runtime, "GET", "/api/skills/doc", query={"name": "research_brief"})
        self.assertEqual(skill_doc_resp.status_code, 200)
        skill_doc = json.loads(skill_doc_resp.body)
        self.assertEqual(skill_doc["origin"], "bundled")
        self.assertIn("# Research Brief", skill_doc["content"])

        conn_ref_resp = await dispatch(
            self.runtime,
            "GET",
            "/api/connectors/doc",
            query={"name": "team_notes", "reference": "schema.md"},
        )
        self.assertEqual(conn_ref_resp.status_code, 200)
        conn_ref = json.loads(conn_ref_resp.body)
        self.assertEqual(conn_ref["origin"], "custom")
        self.assertIn("Fields: title, body.", conn_ref["content"])

        missing_resp = await dispatch(self.runtime, "GET", "/api/skills/doc", query={"name": "no_such_skill"})
        self.assertEqual(missing_resp.status_code, 404)

        bad_resp = await dispatch(
            self.runtime,
            "GET",
            "/api/connectors/doc",
            query={"name": "team_notes", "reference": "../CONNECTOR.md"},
        )
        self.assertEqual(bad_resp.status_code, 400)


if __name__ == "__main__":
    unittest.main()
