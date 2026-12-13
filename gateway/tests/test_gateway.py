import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("model_gateway", ROOT / "scripts" / "model-gateway.py")
gateway = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gateway)


def model(identifier="coder", **changes):
    value = {"id": identifier, "type": "chat", "capabilities": {"tools": {"supported": True}},
             "api": {"chat-completions": {"base_url": gateway.OPENCODE_BASE}},
             "cost": {"text": {"input": {"price": 1}}}}
    value.update(changes)
    return value


class GatewayTests(unittest.TestCase):
    def test_catalog_requires_paid_chat_tools_and_known_endpoint(self):
        catalog = {"data": [model(), model("free", cost={}), model("embed", type="embedding"),
                            model("no-tools", capabilities={}), model("responses", api={}),
                            model("other-host", api={"chat-completions": {"base_url": "https://other/v1"}})]}
        self.assertEqual(gateway.compatible_models(catalog), ["coder"])

    def test_each_provider_works_alone_and_uses_secret_references(self):
        for opencode, chatgpt, expected in [(["coder"], [], "opencode-coder"), ([], ["gpt-coder"], "chatgpt-gpt-coder")]:
            config = gateway.configuration(opencode, chatgpt, [])
            self.assertEqual([entry["model_name"] for entry in config["model_list"]], [expected])
            self.assertEqual(config["general_settings"]["master_key"], "os.environ/LITELLM_API_KEY")
        config = gateway.configuration(["coder"], [], [])
        self.assertEqual(config["model_list"][0]["litellm_params"]["api_key"], "os.environ/OPENCODE_API_KEY")

    def test_extra_provider_and_duplicate_alias_validation(self):
        config = gateway.configuration([], [], ["local=openai/model"])
        self.assertEqual(config["model_list"][0]["model_name"], "local")
        for args in [([], [], []), (["a/b", "a-b"], [], []), ([], [], ["invalid"]), ([], ["a"], ["chatgpt-a=openai/b"])]:
            with self.assertRaises(ValueError):
                gateway.configuration(*args)

    def test_configure_chatgpt_does_not_ask_for_upstream_credentials(self):
        args = SimpleNamespace(opencode=False, opencode_model=[], chatgpt_model=["coder"], extra_model=[], extra_env=[], replace=False)
        with tempfile.TemporaryDirectory() as folder, patch.object(gateway, "ROOT", Path(folder)), patch.object(gateway.getpass, "getpass") as prompt:
            gateway.configure(args)
            prompt.assert_not_called()
            config = json.loads((Path(folder) / ".model-gateway/config.json").read_text())
            self.assertEqual(config["model_list"][0]["model_name"], "chatgpt-coder")
            self.assertNotIn("OPENCODE_API_KEY", (Path(folder) / ".model-gateway.env").read_text())
            with self.assertRaises(ValueError):
                gateway.configure(args)

    def test_reserved_extra_environment_is_rejected(self):
        for name in ("LITELLM_API_KEY", "CHATGPT_API_BASE", "PATH", "HOME", "LD_PRELOAD"):
            args = SimpleNamespace(opencode=False, opencode_model=[], chatgpt_model=["coder"], extra_model=[], extra_env=[name], replace=False)
            with tempfile.TemporaryDirectory() as folder, patch.object(gateway, "ROOT", Path(folder)), patch.object(gateway.getpass, "getpass") as prompt:
                with self.assertRaises(ValueError):
                    gateway.configure(args)
                prompt.assert_not_called()
                self.assertFalse((Path(folder) / ".model-gateway.env").exists())

    def test_missing_chatgpt_login_prevents_proxy_start(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(gateway, "ROOT", Path(folder)), patch.object(gateway.subprocess, "call", return_value=1) as call:
            config_dir = Path(folder) / ".model-gateway"
            config_dir.mkdir()
            (config_dir / "config.json").write_text(json.dumps(gateway.configuration([], ["coder"], [])))
            with self.assertRaisesRegex(ValueError, "login is missing"):
                gateway.compose("up")
            self.assertEqual(call.call_count, 1)
            self.assertIn("/tokens/auth.json", call.call_args.args[0][-1])

    def test_opencode_only_start_skips_auth_check(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(gateway, "ROOT", Path(folder)), patch.object(gateway.subprocess, "call", return_value=0) as call:
            config_dir = Path(folder) / ".model-gateway"
            config_dir.mkdir()
            (config_dir / "config.json").write_text(json.dumps(gateway.configuration(["coder"], [], [])))
            self.assertEqual(gateway.compose("up"), 0)
            self.assertEqual(call.call_count, 1)
            self.assertEqual(call.call_args.args[0][-5:], ["up", "--build", "-d", "app", "model-gateway"])


if __name__ == "__main__":
    unittest.main()
