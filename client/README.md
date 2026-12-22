# Personal Harness client

Install with `python -m pip install "git+https://github.com/SupradeepDanturti/personal-agent-harness.git@REVISION#subdirectory=client"` after substituting the server commit for REVISION. This lightweight package talks to the existing local server on port 8788. It shares the selected model, chat queue, accounts, tools and storage. It does not start another runtime.

Use `Harness(token).ask(text, allowed, dispatch=callback)` for speech. The host checks permission before every local action and validates the name and arguments. An optional random dashboard key belongs to a single chat turn. It stays in memory. Tools expire on completion, receive no automatic retries, and are unavailable to background workflows. Dashboard turns stay separate to preserve device authorization.

Only a trusted server should call `forward`. Authenticate every request, enforce same-origin writes, restrict responses to the expected types and keep the bearer token out of the browser. Serve the built index with its harness-host meta value set to dashboard and mount assets and API under the same directory. The standalone server continues to require token authentication.
