# Model accounts and optional external gateway

## Connect from chat

In the Docker app, open the model menu beside the send button and choose **Connect models**. No setup script is needed.

- **ChatGPT**. Select **Sign in with ChatGPT**. Open the OpenAI verification link, enter the code shown in the app and authorize access. The dialog checks for completion. Chat, tasks, workflows and schedules list every visible model your account supports through Codex. Use **Refresh models** to check for changes without signing in again. Device login must be enabled for your ChatGPT account or workspace. Only enter a code you requested yourself, on the OpenAI verification page. A supported Codex model and subscription are required.
- **OpenCode**. Open Console from the dialog. In Account, create a personal API key and paste it into the masked field in the app. The service checks access against the authenticated Console API and lists compatible tool-enabled chat models from the workspace. OpenCode Go and paid credits are labeled separately. Credit models can incur usage charges.

Close the dialog and select a connected model. **Disconnect** removes that provider's local credentials. Revoke the key or session on the provider's website to invalidate access there. The workspace owner controls shared account connections. Credentials persist in the private Docker volume named `model-credentials`. Protect that volume and its backups. The app communicates with the account service over a dedicated Unix socket. No account service port is published. A standalone Python server without that socket can still use native models or an external proxy.

## Choose a model

Open the model picker in the composer. Choose **Connect models** and then **Refresh models** after setup. Changing models affects future messages in this chat tab. The selected provider receives the message and its context, which can include previous messages from other models, remembered information, attachments and tool results. Use a new chat when appropriate and review what you share. Keys stay on the server.

A connected ChatGPT subscription can run chat, subagents, workflows, hosted web research, scheduled tasks and semantic retrieval without an OpenAI API key. Choose your model in chat to set the workspace default for new work. The task, workflow and schedule forms allow a different selection for an individual run. Every stage, retry and scheduled occurrence keeps the model saved when its job was created. Legacy jobs without a saved selection use the workspace default. A disconnected provider must be reconnected to continue its jobs.

Hosted web research is supported on the built-in ChatGPT connection and native OpenAI route. Other LiteLLM chat models can run tasks and workflows with function tools. They cannot use the hosted search workflow. Connected tools such as Google still need their own authorizations. The local token budget and provider plan limits still apply.

## Optional standalone LiteLLM proxy

The instructions below are for administrators running a separate proxy. They use an independent credential volume. Normal Docker app sign-in uses the dialog above.

The optional overlay sets the app's `LITELLM_BASE_URL` and `LITELLM_API_KEY` for that proxy. Its host endpoint is `http://127.0.0.1:4000/v1`.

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
docker build -t personal-agent-harness:model-accounts gateway
docker run --rm --network none -e PYTHONPATH=/srv -v "${PWD}/gateway/tests:/project/gateway/tests:ro" -v "${PWD}/scripts/model-gateway.py:/project/scripts/model-gateway.py:ro" --entrypoint python personal-agent-harness:model-accounts -m unittest discover -s /project/gateway/tests -v
```

These tests cover provider selection, aliases, secret references, setup behavior and login ordering without credentials or network access. They do not validate billing, account availability, actual device login, or live provider completions.
