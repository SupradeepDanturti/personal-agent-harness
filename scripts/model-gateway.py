import argparse
import getpass
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
CATALOG_URL = "https://opencode.ai/inference/v1/models"
OPENCODE_BASE = "https://opencode.ai/inference/openai/v1"


def compatible_models(catalog):
    result = []
    for model in catalog.get("data", []):
        api = model.get("api", {}).get("chat-completions", {})
        tools = model.get("capabilities", {}).get("tools", {})
        prices = model.get("cost", {}).get("text", {})
        paid = any(prices.get(kind, {}).get("price", 0) > 0 for kind in ("input", "output"))
        if (model.get("type") == "chat" and tools.get("supported") is True
                and api.get("base_url") == OPENCODE_BASE and paid):
            result.append(model["id"])
    return sorted(result)


def discover(key):
    headers = {"User-Agent": "personal-agent-harness/1.0"}
    if key:
        headers["Authorization"] = "Bearer " + key
    request = urllib.request.Request(CATALOG_URL, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return compatible_models(json.load(response))


def alias(provider, model):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", model):
        raise ValueError("Invalid model ID")
    return provider + "-" + model.replace("/", "-")


def configuration(opencode, chatgpt, extra):
    models = []
    for model in opencode:
        models.append({"model_name": alias("opencode", model), "litellm_params": {
            "model": "openai/" + model, "api_base": OPENCODE_BASE,
            "api_key": "os.environ/OPENCODE_API_KEY"}})
    for model in chatgpt:
        models.append({"model_name": alias("chatgpt", model), "litellm_params": {
            "model": "chatgpt/" + model}})
    for item in extra:
        name, separator, model = item.partition("=")
        if not separator or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) or "/" not in model:
            raise ValueError("Extra models must be alias=provider/model")
        models.append({"model_name": name, "litellm_params": {"model": model}})
    names = [item["model_name"] for item in models]
    if not names or len(names) != len(set(names)):
        raise ValueError("Select at least one model with unique aliases")
    return {"model_list": models, "general_settings": {
        "master_key": "os.environ/LITELLM_API_KEY"}, "litellm_settings": {
        "telemetry": False, "set_verbose": False, "request_timeout": 120}}


def configure(args):
    env_path = ROOT / ".model-gateway.env"
    config_path = ROOT / ".model-gateway" / "config.json"
    if (env_path.exists() or config_path.exists()) and not args.replace:
        raise ValueError("Gateway setup exists; use --replace to overwrite it")
    key = getpass.getpass("OpenCode Console API key: ") if args.opencode else ""
    if args.opencode and not key:
        raise ValueError("OpenCode API key is required")
    opencode = discover(key) if args.opencode else []
    if args.opencode_model:
        unavailable = set(args.opencode_model) - set(opencode)
        if unavailable:
            raise ValueError("Requested OpenCode model is absent or incompatible: " + ", ".join(sorted(unavailable)))
        opencode = args.opencode_model
    if args.opencode and not opencode:
        raise ValueError("No paid OpenCode chat-completions tool models found")
    config = configuration(opencode, args.chatgpt_model, args.extra_model)
    master_key = "sk-" + secrets.token_urlsafe(32)
    values = {"LITELLM_API_KEY": master_key}
    if key:
        values["OPENCODE_API_KEY"] = key
    for variable in args.extra_env:
        if (not re.fullmatch(r"[A-Z][A-Z0-9_]*(?:_API_KEY|_API_BASE|_BASE_URL|_ACCESS_TOKEN)", variable)
                or variable.startswith(("LITELLM_", "CHATGPT_")) or variable in values):
            raise ValueError("Invalid or duplicate environment variable")
        values[variable] = getpass.getpass(variable + ": ")
    if any("\n" in value or "\r" in value or "'" in value for value in values.values()):
        raise ValueError("Credentials cannot contain newlines or single quotes")
    config_path.parent.mkdir(exist_ok=True)
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    env_path.write_text("".join(f"{name}='{value}'\n" for name, value in values.items()), encoding="utf-8")
    if os.name != "nt":
        env_path.chmod(0o600)
        config_path.parent.chmod(0o755)
        config_path.chmod(0o644)
    print("Configured aliases: " + ", ".join(item["model_name"] for item in config["model_list"]))
    print("Run login before up if ChatGPT models were selected.")


def compose(action):
    command = ["docker", "compose", "--env-file", str(ROOT / ".model-gateway.env"),
               "-f", str(ROOT / "compose.yaml"), "-f", str(ROOT / "compose.model-gateway.yaml")]
    if action == "login":
        return subprocess.call(command + ["run", "--build", "--rm", "--no-deps", "model-gateway-login"], cwd=ROOT)
    if action == "up":
        config = json.loads((ROOT / ".model-gateway" / "config.json").read_text(encoding="utf-8"))
        if any(item["litellm_params"]["model"].startswith("chatgpt/") for item in config["model_list"]):
            check = command + ["run", "--build", "--rm", "--no-deps", "--entrypoint", "python", "model-gateway-login",
                               "-c", "from pathlib import Path; import sys; sys.exit(0 if Path('/tokens/auth.json').is_file() else 1)"]
            if subprocess.call(check, cwd=ROOT):
                raise ValueError("ChatGPT login is missing; run login first")
        return subprocess.call(command + ["up", "--build", "-d", "app", "model-gateway"], cwd=ROOT)
    return subprocess.call(command + ["down"], cwd=ROOT)


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("configure")
    setup.add_argument("--opencode", action="store_true")
    setup.add_argument("--opencode-model", action="append", default=[])
    setup.add_argument("--chatgpt-model", action="append", default=[])
    setup.add_argument("--extra-model", action="append", default=[])
    setup.add_argument("--extra-env", action="append", default=[])
    setup.add_argument("--replace", action="store_true")
    commands.add_parser("discover")
    for action in ("login", "up", "down"):
        commands.add_parser(action)
    args = parser.parse_args()
    try:
        if args.command == "configure":
            if args.opencode_model and not args.opencode:
                raise ValueError("--opencode-model requires --opencode")
            configure(args)
        elif args.command == "discover":
            print("\n".join(discover(getpass.getpass("OpenCode Console API key (blank for public catalog): "))))
        else:
            return compose(args.command)
    except (ValueError, OSError, urllib.error.URLError) as error:
        parser.exit(1, str(error) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
