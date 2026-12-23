"""Bootstrap a local Personal Agent Harness workspace with generated secrets."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys


PLACEHOLDER_PREFIXES = ("replace-with-", "changeme", "example")


def detect_tool(name: str, version_args: tuple[str, ...]) -> tuple[bool, str]:
    binary = shutil.which(name)
    if not binary:
        return False, "not found"
    try:
        completed = subprocess.run(
            [binary, *version_args],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except OSError:
        return False, "unavailable"
    output = (completed.stdout or completed.stderr or "").strip().splitlines()
    return completed.returncode == 0, output[0] if output else "available"


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        match = re.fullmatch(r"\s*([A-Z][A-Z0-9_]*)\s*=\s*(.*?)\s*", line)
        if match:
            raw = match.group(2)
            if len(raw) >= 2 and raw[0] in "'\"" and raw[-1] == raw[0]:
                raw = raw[1:-1]
            values[match.group(1)] = raw
    return values


def is_unset_secret(value: str) -> bool:
    cleaned = value.strip()
    if len(cleaned) < 24:
        return True
    lowered = cleaned.lower()
    return any(lowered.startswith(prefix) for prefix in PLACEHOLDER_PREFIXES)


def format_env(values: dict[str, str], ordered_keys: tuple[str, ...]) -> str:
    seen = set()
    lines = []
    for key in ordered_keys:
        if key in values:
            lines.append(f"{key}={values[key]}")
            seen.add(key)
    for key, value in values.items():
        if key not in seen:
            lines.append(f"{key}={value}")
    return "\n".join(lines) + "\n"


def bootstrap_env(
    root: Path,
    *,
    target: str = "dev",
    port: int = 8787,
    openai_key: str = "",
    force: bool = False,
) -> tuple[Path, list[str]]:
    if target not in ("dev", "docker"):
        raise ValueError("Target must be dev or docker")
    if not 1024 <= port <= 65535:
        raise ValueError("Port must be between 1024 and 65535")
    filename = ".dev.vars" if target == "dev" else ".docker.env"
    env_path = root / filename
    existing = parse_env_file(env_path)
    updated = dict(existing)
    generated: list[str] = []

    if force or is_unset_secret(updated.get("HARNESS_TOKEN", "")):
        updated["HARNESS_TOKEN"] = secrets.token_urlsafe(36)
        generated.append("HARNESS_TOKEN")
    if force or is_unset_secret(updated.get("CREDENTIAL_KEY", "")):
        updated["CREDENTIAL_KEY"] = secrets.token_urlsafe(36)
        generated.append("CREDENTIAL_KEY")

    updated.setdefault("OPENAI_MODEL", "gpt-6-luna")
    updated.setdefault("DAILY_TOKEN_LIMIT", "200000")
    if openai_key:
        updated["OPENAI_API_KEY"] = openai_key
    else:
        updated.setdefault("OPENAI_API_KEY", "")

    if target == "dev":
        updated.setdefault("LOCAL_PORT", str(port))
        updated.setdefault("SERVE_FRONTEND", "true")
        updated.setdefault("FRONTEND_DIST_DIR", "frontend/dist")
        updated.setdefault("RUN_TOKEN_RESERVATION", "100000")
        updated.setdefault("ENABLE_DOCKER_EXECUTION", "false")
        updated.setdefault("DOCKER_IMAGE", "python:3.12-slim")
        ordered = (
            "HARNESS_TOKEN",
            "CREDENTIAL_KEY",
            "OPENAI_API_KEY",
            "OPENAI_MODEL",
            "LOCAL_PORT",
            "SERVE_FRONTEND",
            "FRONTEND_DIST_DIR",
            "DAILY_TOKEN_LIMIT",
            "RUN_TOKEN_RESERVATION",
            "ENABLE_DOCKER_EXECUTION",
            "DOCKER_IMAGE",
        )
    else:
        updated.setdefault("HARNESS_ALLOWED_HOSTS", "")
        updated.setdefault("MCP_TRUSTED_LOCAL_URLS", "")
        ordered = (
            "HARNESS_TOKEN",
            "CREDENTIAL_KEY",
            "OPENAI_API_KEY",
            "OPENAI_MODEL",
            "DAILY_TOKEN_LIMIT",
            "GOOGLE_CLIENT_ID",
            "GOOGLE_CLIENT_SECRET",
            "HARNESS_ALLOWED_HOSTS",
            "MCP_TRUSTED_LOCAL_URLS",
        )

    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.write_text(format_env(updated, ordered), encoding="utf-8")
    return env_path, generated


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        default=str(Path(__file__).resolve().parents[1]),
        help="Workspace root directory",
    )
    parser.add_argument(
        "--target",
        choices=("dev", "docker"),
        default="dev",
        help="Write .dev.vars (dev) or .docker.env (docker)",
    )
    parser.add_argument("--port", type=int, default=8787, help="Local port for dev target")
    parser.add_argument("--openai-key", default="", help="Optional OpenAI API key")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Regenerate HARNESS_TOKEN and CREDENTIAL_KEY even when already set",
    )
    parser.add_argument(
        "--non-interactive",
        action="store_true",
        help="Skip interactive prompts",
    )
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()

    print("Personal Agent Harness Setup Wizard")
    print("-" * 36)
    checks = (
        ("Python", (sys.version.split()[0], True)),
        ("uv", detect_tool("uv", ("--version",))[::-1]),
        ("Node", detect_tool("node", ("--version",))[::-1]),
        ("Docker", detect_tool("docker", ("--version",))[::-1]),
    )
    for label, (detail, ok) in checks:
        state = "OK" if ok else "MISSING"
        print(f"  [{state:7}] {label}: {detail}")

    target = args.target
    openai_key = args.openai_key.strip()
    if not args.non_interactive and sys.stdin.isatty():
        chosen = input(f"Environment file target [dev/docker] ({target}): ").strip().lower()
        if chosen in ("dev", "docker"):
            target = chosen
        if not openai_key:
            openai_key = input("Optional OPENAI_API_KEY (leave blank to configure later): ").strip()

    env_path, generated = bootstrap_env(
        root,
        target=target,
        port=args.port,
        openai_key=openai_key,
        force=args.force,
    )
    print(f"\nConfigured {env_path}")
    if generated:
        print("Generated strong local secrets: " + ", ".join(generated))
    else:
        print("Kept existing HARNESS_TOKEN and CREDENTIAL_KEY (pass --force to rotate).")

    print("\nNext steps:")
    if target == "dev":
        print("  1. Build the frontend:    npm --prefix frontend run build")
        print("  2. Start the harness:     uv run --project backend harness-server")
        print(f"  3. Open in your browser:  http://127.0.0.1:{args.port}")
    else:
        print("  1. Start with Docker:     docker compose up --build")
        print(f"  2. Open in your browser:  http://127.0.0.1:{args.port}")
    print(f"  4. Link AetherDeck (Jarvis desk cockpit):  make connect HARNESS_ENV={env_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
