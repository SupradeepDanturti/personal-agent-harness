# Optional model gateway

The harness can use one isolated LiteLLM Proxy for OpenCode Console, ChatGPT subscription models, and other LiteLLM providers. The base Compose deployment is unchanged. Python 3.10+ and Docker Compose v2 are required for this optional setup.

The overlay sets the app's `LITELLM_BASE_URL=http://model-gateway:4000/v1` and `LITELLM_API_KEY` to a generated gateway key. The proxy exposes OpenAI-compatible `GET /v1/models` and `POST /v1/chat/completions`, including streaming and tool calls. Its model list contains configured aliases such as `opencode-<model-id>` and `chatgpt-<model-id>`. The host endpoint is `http://127.0.0.1:4000/v1`.

## Choose a model

Open the model picker in the composer. Choose **Connect models** and then **Refresh models** after setup. Changing models affects future messages in this chat tab. The selected provider receives the message and its context, which can include previous messages from other models, remembered information, attachments and tool results. Use a new chat when appropriate and review what you share. Keys stay on the server.

Gateway chat supports ordinary replies, reaction-only replies and function tools. Native GPT-6 Luna handles hosted research, specialist workflows, semantic history searches and model schedules. Select it explicitly for those features. An unavailable gateway choice blocks sending until you choose an available model or reconnect. Saved Markdown reports can still be converted to HTML locally.

## Configure providers

Run from the repository root. In WSL or Linux use `python3` in place of `python`. Setup prompts for credentials without echoing them and writes only ignored `.model-gateway.env` and `.model-gateway/config.json`. It never imports credentials from OpenCode, Codex, browsers, or your home directory. Keep the generated environment file private; on Windows restrict its ACL to your account. `--replace` explicitly replaces an existing setup and rotates the gateway key.

For OpenCode only:

```powershell
python scripts/model-gateway.py discover
python scripts/model-gateway.py configure --opencode
python scripts/model-gateway.py up
```

Create a personal key in [OpenCode Console](https://opencode.ai/docs/console/api) under Account → Personal API keys, or have an admin create a service account key. Service account keys need Models → Read and inference access. This is a Console API key, not a ChatGPT credential or an OpenAI API key.

Discovery queries the [workspace-aware inference catalog](https://opencode.ai/docs/console/api/models) using the supplied key, selecting only paid chat models with explicit tool support and the OpenAI Chat Completions API family. Free chat models are excluded because [OpenCode restricts external clients](https://opencode.ai/docs/console/api/inference/). Responses-only, Anthropic-only, embedding, missing-capability and non-tool models are excluded. Catalog visibility does not guarantee budget, billing or regional access. To select a subset, repeat `--opencode-model <id>` alongside `--opencode`. Discovery fails closed when compatible metadata is missing; it does not guess capabilities. The upstream base is `https://opencode.ai/inference/openai/v1`.

For ChatGPT only, choose a currently supported Codex model for your subscription:

```powershell
python scripts/model-gateway.py configure --chatgpt-model gpt-6.1-sol
python scripts/model-gateway.py login
python scripts/model-gateway.py up
```

The model name above is an example from [LiteLLM's native ChatGPT provider documentation](https://docs.litellm.ai/docs/providers/chatgpt); availability depends on your account and can change. Repeat `--chatgpt-model` to expose multiple models. There is no reliable unauthenticated subscription model discovery; configuration is explicit and unsupported models return upstream errors.

Login is an interactive, synchronous native LiteLLM device flow in a temporary container. Open the printed verification URL yourself and enter the device code. Device login must be enabled in your ChatGPT security settings or allowed by your workspace admin. No login is attempted by the proxy. `up` checks for an auth file before starting a ChatGPT deployment; expired or revoked credentials still require a fresh `login`. Stop the gateway before signing in again to avoid concurrent refresh writes.

The dedicated `model-gateway-chatgpt` named volume is mounted writable only in the proxy and login containers at `/tokens`. It stores `auth.json`, persists across `down` and container recreation, and permits refresh-token rotation. No host credential directory is mounted. This login belongs only to this Compose project and does not change the host Codex or OpenCode account. One worker minimizes refresh races. To revoke access, sign out the session in ChatGPT security settings; remove this dedicated volume separately if you also want to erase its local tokens. To erase local gateway tokens after `down`, list volumes with `docker volume ls --filter label=com.docker.compose.volume=model-gateway-chatgpt`, identify this project's dedicated volume, then remove that exact name with `docker volume rm <volume-name>`. Do not delete the app's `assistant-state` volume or use `down -v`.

Combine providers by passing both `--opencode` and `--chatgpt-model <id>`. Either provider works independently; an OpenCode-only setup never starts the ChatGPT login flow.

Other LiteLLM providers can be added explicitly:

```powershell
python scripts/model-gateway.py configure --extra-model openai-small=openai/gpt-4.1-mini --extra-env OPENAI_API_KEY
python scripts/model-gateway.py up
```

Repeat `--extra-model alias=provider/model` and `--extra-env VARIABLE` as needed. Extra environment names must end in `_API_KEY`, `_API_BASE`, `_BASE_URL` or `_ACCESS_TOKEN`; reserved `LITELLM_` and `CHATGPT_` settings cannot be overridden. Choose chat-completion models that support tools, and use the provider's documented credential environment variables. Extra aliases are not automatically checked against a catalog. Setup rejects duplicate aliases. All setup variants replace the entire selected provider set.

## Operate and verify

`python scripts/model-gateway.py down` stops the combined deployment without removing volumes. The equivalent manual invocation is:

```powershell
docker compose --env-file .model-gateway.env -f compose.yaml -f compose.model-gateway.yaml up --build -d app model-gateway
```

For manual ChatGPT login, use the same Compose files and environment file with `run --build --rm --no-deps model-gateway-login` before `up`. Avoid printing `docker compose config` or dumping container environments because they contain credentials.

For a host-side API check, load the generated gateway key into your client privately, then request `GET http://127.0.0.1:4000/v1/models` with `Authorization: Bearer <gateway-key>`. Use one returned alias in a chat completion and send a `tools` function definition to verify a full tool-call round trip before choosing it for an agent. A successful catalog response alone does not validate upstream credentials or tool behavior. The app reads this same alias catalog through `/v1`.

The image pins LiteLLM `1.113.4` with its proxy extra, including the native ChatGPT dependencies. It runs as UID/GID 10001 with dropped capabilities, a read-only root, a temporary filesystem, bounded resources and localhost-only host publishing. The app never receives upstream keys or ChatGPT tokens. The gateway needs outbound network access to selected providers; do not publish port 4000 beyond localhost. The readiness check is local liveness, so provider health must be checked with an actual authenticated request.

Run offline contract tests with:

```powershell
python -m unittest discover -s gateway/tests -v
```

These tests cover provider selection, aliases, secret references, setup behavior and login ordering without credentials or network access. They do not validate billing, account availability, actual device login, or live provider completions.
