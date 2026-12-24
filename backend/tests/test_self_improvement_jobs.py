from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from harness.api.routes import dispatch
from harness.application.runtime import Runtime
from harness.core.config import Config
from harness.knowledge.index import RepairQueue
from harness.persistence.store import LocalStore
from harness.scheduling.self_improvement import (
    COMPACTION_THRESHOLD_CHARS,
    JOBS,
    JOBS_BY_NAME,
    PROMPTS_DIR,
    SelfImprovementManager,
    load_job_prompt,
)
from harness.workspace.home import MarkdownHome
from tests.offline_loop import OfflineAsyncCase


def _utc_ms(iso: str) -> int:
    return int(datetime.fromisoformat(iso).replace(tzinfo=timezone.utc).timestamp() * 1000)


class SelfImprovementPromptTests(unittest.TestCase):
    def test_all_seven_prompt_files_exist_and_are_distinct(self):
        expected = {
            "memory",
            "relationships",
            "goals",
            "shopping",
            "travel",
            "alignment",
            "skill_improvement",
        }
        self.assertEqual(set(JOBS_BY_NAME.keys()), expected)
        self.assertEqual(len(JOBS), 7)

        hashes = set()
        for spec in JOBS:
            path = PROMPTS_DIR / spec.prompt_path
            self.assertTrue(path.is_file(), f"Missing prompt file: {path}")
            content = load_job_prompt(spec.name)
            self.assertGreater(len(content), 400, spec.name)
            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
            self.assertNotIn(digest, hashes, f"Duplicate prompt content for {spec.name}")
            hashes.add(digest)

            lower = content.lower()
            self.assertIn("purpose", lower, spec.name)
            self.assertIn("target paths", lower, spec.name)
            self.assertIn("provenance", lower, spec.name)
            self.assertIn("scratchpad", lower, spec.name)
            self.assertIn("recheck", lower, spec.name)
            self.assertIn("notes.md", lower, spec.name)
            self.assertIn("40,000", content, spec.name)
            self.assertNotIn("claude duet", lower, spec.name)
            self.assertNotIn("muse", lower, spec.name)
            for target in spec.target_docs:
                if target != "memory/YYYY-MM-DD.md":
                    self.assertIn(target, content, f"{spec.name} missing target {target}")


class SelfImprovementManagerTests(OfflineAsyncCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = MarkdownHome(self.root / "home")
        self.home.bootstrap()
        self.store = LocalStore(":memory:")
        self.manager = SelfImprovementManager(self.store, self.home)
        self.now = _utc_ms("2026-12-24T05:00:00")

    async def asyncTearDown(self):
        self.store.close()
        self.tmp.cleanup()

    async def test_sync_schedules_is_idempotent_for_all_seven_jobs(self):
        first = self.manager.sync_schedules(now=self.now, timezone_name="UTC")
        self.assertEqual(len(first), 7)
        second = self.manager.sync_schedules(now=self.now, timezone_name="UTC")
        self.assertEqual(len(second), 7)
        self.assertEqual([s["id"] for s in first], [s["id"] for s in second])
        self.assertEqual([s["nextRunAt"] for s in first], [s["nextRunAt"] for s in second])

    async def test_all_seven_jobs_audit_log_and_rewrite_notes(self):
        msg = self.store.add_message("user", "Remember I prefer morning deep work blocks.")
        self.store.save_memory(
            {
                "kind": "preference",
                "text": "Prefers morning deep work blocks.",
                "source": msg["id"],
                "sourceIds": [msg["id"]],
                "provenance": "explicit",
            }
        )
        self.store.save_memory(
            {
                "kind": "person",
                "text": "Jordan - coordinates launch reviews",
                "source": msg["id"],
                "sourceIds": [msg["id"]],
                "provenance": "explicit",
            }
        )
        self.store.create_goal({"title": "Launch Site", "description": "Publish docs portal."})

        for spec in JOBS:
            result = await self.manager.run_job(spec.name, now=self.now)
            self.assertEqual(result["status"], "completed", result)
            self.assertEqual(result["job"], spec.name)

            row = self.store.db.execute(
                "SELECT id, job, status, started_at, finished_at, changed_paths, rebuilt_docs, summary, error "
                "FROM self_improvement_runs WHERE id=?",
                (result["id"],),
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["job"], spec.name)
            self.assertEqual(row["status"], "completed")
            self.assertEqual(row["started_at"], self.now)
            self.assertGreaterEqual(row["finished_at"], self.now)
            self.assertIsNone(row["error"])
            self.assertIsInstance(json.loads(row["changed_paths"]), list)
            self.assertIsInstance(json.loads(row["rebuilt_docs"]), list)

            notes = self.manager.notes(spec.name)
            self.assertTrue(notes["exists"])
            self.assertIn("## What Changed and Why", notes["content"])
            self.assertIn("## Standing Decisions", notes["content"])
            self.assertIn("## Deferred Items for Next Run", notes["content"])
            self.assertIn(result["id"], notes["content"])

        daily = self.home.read_file("memory/2026-12-24.md")["content"]
        self.assertIn("Prefers morning deep work blocks.", daily)
        people = self.home.read_file("memory/people/INDEX.md")["content"]
        self.assertIn("Jordan - coordinates launch reviews", people)
        heartbeat = self.home.read_file("HEARTBEAT.md")["content"]
        self.assertIn("Launch Site", heartbeat)
        self.assertTrue((self.home.root / "workspace/goals/launch-site/GOAL.md").is_file())

    async def test_alignment_local_maintenance_syncs_open_repairs(self):
        repair = RepairQueue(self.store).create("correction", "memory:m1", "Fix stale entry")
        result = await self.manager.run_job("alignment", now=self.now)
        self.assertEqual(result["status"], "completed")
        self.assertIn("dreams/alignment/derived/ALIGNMENT_SYNTHESIS.md", result["changedPaths"])
        content = self.home.read_file("dreams/alignment/derived/ALIGNMENT_SYNTHESIS.md")["content"]
        self.assertIn(f"repair:{repair['id']}", content)
        self.assertIn("memory:m1", content)

    async def test_compaction_rebuilds_oversized_document_with_detail_files(self):
        sections = ["# Curated Memory\n\nHigh-signal lasting facts.\n"]
        for i in range(20):
            sections.append(f"## Topic {i}\n\n" + (f"Detailed verified fact {i}. " * 110))
        oversized = "\n\n".join(sections)
        self.assertGreater(len(oversized), COMPACTION_THRESHOLD_CHARS)
        self.home.write_file("MEMORY.md", oversized)

        result = await self.manager.run_job("memory", now=self.now)
        self.assertEqual(result["status"], "completed", result)
        self.assertIn("MEMORY.md", result["rebuiltDocs"])

        rebuilt = self.home.read_file("MEMORY.md")["content"]
        self.assertLessEqual(len(rebuilt), COMPACTION_THRESHOLD_CHARS)
        self.assertIn("## Detail Files", rebuilt)

        extracted = [p for p in result["changedPaths"] if p.startswith("memory/topics/")]
        self.assertEqual(len(extracted), 1)
        self.assertIn(extracted[0], rebuilt)
        detail_content = self.home.read_file(extracted[0])["content"]
        self.assertIn("Detailed verified fact 19.", detail_content)

        row = self.store.db.execute(
            "SELECT rebuilt_docs, changed_paths FROM self_improvement_runs WHERE id=?",
            (result["id"],),
        ).fetchone()
        self.assertIn("MEMORY.md", json.loads(row["rebuilt_docs"]))
        self.assertIn(extracted[0], json.loads(row["changed_paths"]))

    async def test_compaction_handles_single_oversized_block_without_headings(self):
        blob = "# Shopping Profile\n\n" + ("Durable sizing detail line.\n" * 2000)
        self.assertGreater(len(blob), COMPACTION_THRESHOLD_CHARS)
        self.home.write_file("memory/shopping/PROFILE.md", blob)

        result = await self.manager.run_job("shopping", now=self.now)
        self.assertEqual(result["status"], "completed", result)
        self.assertIn("memory/shopping/PROFILE.md", result["rebuiltDocs"])
        rebuilt = self.home.read_file("memory/shopping/PROFILE.md")["content"]
        self.assertLessEqual(len(rebuilt), COMPACTION_THRESHOLD_CHARS)
        self.assertIn("## Detail Files", rebuilt)
        detail_files = [p for p in result["changedPaths"] if p.startswith("memory/shopping/") and p != "memory/shopping/PROFILE.md"]
        self.assertEqual(len(detail_files), 1)
        self.assertIn(detail_files[0], rebuilt)

    async def test_mocked_async_model_runner_and_failure_recording(self):
        seen = []

        async def ok_runner(prompt, context):
            seen.append((prompt, json.loads(context)))
            return (
                "```json\n"
                + json.dumps(
                    {
                        "summary": "Refined travel preferences and recorded Kyoto trip.",
                        "updates": {
                            "memory/travel/PROFILE.md": "# Travel Profile\n\n- Window seat preference (source: `message:m1`).\n",
                            "memory/travel/HISTORY.md": "# Travel History\n\n## 2026 Autumn\n\n- Completed trip to Kyoto (source: `event:e1`).\n",
                        },
                        "standingDecisions": ["Keep ID numbers out of travel notes."],
                        "deferredItems": ["Add hotel rating after next trip."],
                    }
                )
                + "\n```"
            )

        res = await self.manager.run_job("travel", model_runner=ok_runner, now=self.now)
        self.assertEqual(res["status"], "completed")
        self.assertEqual(len(seen), 1)
        self.assertIn("Travel Profile", seen[0][0])
        self.assertEqual(seen[0][1]["job"], "travel")
        self.assertIn("Window seat preference", self.home.read_file("memory/travel/PROFILE.md")["content"])
        notes = self.manager.notes("travel")["content"]
        self.assertIn("Keep ID numbers out of travel notes.", notes)
        self.assertIn("Add hotel rating after next trip.", notes)

        async def failing_runner(prompt, context):
            raise RuntimeError("Upstream model timeout")

        failed = await self.manager.run_job("travel", model_runner=failing_runner, now=self.now + 1000)
        self.assertEqual(failed["status"], "failed")
        self.assertIn("Upstream model timeout", failed["error"])
        failed_notes = self.manager.notes("travel")["content"]
        self.assertIn("failed", failed_notes.lower())
        self.assertIn("Upstream model timeout", failed_notes)

        async def invalid_json_runner(prompt, context):
            return "not json at all"

        bad = await self.manager.run_job("travel", model_runner=invalid_json_runner, now=self.now + 2000)
        self.assertEqual(bad["status"], "failed")
        self.assertIn("invalid JSON", bad["error"])

    async def test_post_edit_coherence_check_catches_broken_document(self):
        async def broken_fence_runner(prompt, context):
            return json.dumps(
                {
                    "summary": "Wrote broken markdown fence.",
                    "updates": {
                        "memory/shopping/PROFILE.md": "# Shopping Profile\n\n```yaml\nkey: value\n",
                    },
                }
            )

        res = await self.manager.run_job("shopping", model_runner=broken_fence_runner, now=self.now)
        self.assertEqual(res["status"], "failed")
        self.assertIn("Coherence check failed", res["error"])
        self.assertIn("unbalanced", res["error"].lower())
        notes = self.manager.notes("shopping")["content"]
        self.assertIn("Coherence Check", notes)
        self.assertIn("issues:", notes)

        checked = []

        def custom_hook(path, content):
            checked.append(path)
            return ["custom defect"] if "defect" in content else []

        manager_with_hook = SelfImprovementManager(self.store, self.home, coherence_check=custom_hook)

        async def defect_runner(prompt, context):
            return json.dumps(
                {
                    "summary": "Wrote custom defect.",
                    "updates": {"memory/shopping/PROFILE.md": "# Shopping Profile\n\nHas defect here.\n"},
                }
            )

        hooked = await manager_with_hook.run_job("shopping", model_runner=defect_runner, now=self.now + 1000)
        self.assertEqual(hooked["status"], "failed")
        self.assertIn("memory/shopping/PROFILE.md", checked)
        self.assertIn("custom defect", hooked["error"])

    async def test_skill_improvement_protects_unmanaged_entries(self):
        self.home.write_file(
            "workspace/custom-skills/managed-one/skill.yaml",
            "name: managed-one\nskill_improvement:\n  managed: true\n",
        )
        self.home.write_file(
            "workspace/custom-skills/managed-one/SKILL.md",
            "# Managed One\n\nOriginal managed skill.\n",
        )
        self.home.write_file(
            "workspace/custom-skills/unmanaged-one/skill.yaml",
            "name: unmanaged-one\nskill_improvement:\n  managed: false\n",
        )
        self.home.write_file(
            "workspace/custom-skills/unmanaged-one/SKILL.md",
            "# Unmanaged One\n\nMust stay untouched.\n",
        )

        async def edit_managed(prompt, context):
            return json.dumps(
                {
                    "summary": "Improved managed skill.",
                    "updates": {
                        "workspace/custom-skills/managed-one/SKILL.md": "# Managed One\n\nRefined managed skill.\n",
                    },
                }
            )

        ok = await self.manager.run_job("skill_improvement", model_runner=edit_managed, now=self.now)
        self.assertEqual(ok["status"], "completed", ok)
        self.assertIn("Refined managed skill.", self.home.read_file("workspace/custom-skills/managed-one/SKILL.md")["content"])

        async def edit_unmanaged(prompt, context):
            return json.dumps(
                {
                    "summary": "Tried editing unmanaged skill.",
                    "updates": {
                        "workspace/custom-skills/unmanaged-one/SKILL.md": "# Tampered\n",
                    },
                }
            )

        blocked = await self.manager.run_job("skill_improvement", model_runner=edit_unmanaged, now=self.now + 1000)
        self.assertEqual(blocked["status"], "failed")
        self.assertIn("outside the allowed scope", blocked["error"])
        self.assertIn("Must stay untouched.", self.home.read_file("workspace/custom-skills/unmanaged-one/SKILL.md")["content"])


class SelfImprovementApiTests(OfflineAsyncCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.config = Config(
            root=self.root,
            data_dir=self.root / ".assistant",
            home_dir=self.root / "home",
            token="s" * 32,
            encryption_secret="k" * 32,
        )
        self.runtime = Runtime(self.config)

    async def asyncTearDown(self):
        await self.runtime.close()
        self.tmp.cleanup()

    async def test_http_routes_status_run_and_notes(self):
        status_resp = await dispatch(self.runtime, "GET", "/api/self-improvement/status")
        self.assertEqual(status_resp.status_code, 200)
        status_data = json.loads(status_resp.body)
        self.assertEqual(status_data["thresholdChars"], COMPACTION_THRESHOLD_CHARS)
        self.assertEqual(len(status_data["jobs"]), 7)

        missing_notes = await dispatch(self.runtime, "GET", "/api/self-improvement/goals/notes")
        self.assertEqual(missing_notes.status_code, 200)
        self.assertFalse(json.loads(missing_notes.body)["exists"])

        run_resp = await dispatch(self.runtime, "POST", "/api/self-improvement/goals/run")
        self.assertEqual(run_resp.status_code, 200)
        run_data = json.loads(run_resp.body)
        self.assertEqual(run_data["job"], "goals")
        self.assertEqual(run_data["status"], "completed")

        notes_resp = await dispatch(self.runtime, "GET", "/api/self-improvement/goals/notes")
        self.assertEqual(notes_resp.status_code, 200)
        notes_data = json.loads(notes_resp.body)
        self.assertTrue(notes_data["exists"])
        self.assertIn(run_data["id"], notes_data["content"])

        bad_resp = await dispatch(self.runtime, "POST", "/api/self-improvement/unknown/run")
        self.assertGreaterEqual(bad_resp.status_code, 400)
