# Frontend

Standalone React/Astryx app. Run npm commands inside this directory, or use
`npm --prefix frontend ...` from the repository root. Dependencies and build
output belong here; there is no root npm project.

```bash
npm ci
npm run dev
npm run check
npm run build
```

The backend starts separately with `uv run --directory backend harness-server`
from the repository root. Vite proxies `/api`, `/oauth` and `/health` to
`http://127.0.0.1:8787`. Set `HARNESS_API_ORIGIN` in the Vite process to override
that address. The static build uses same-origin API requests and is served by
the backend's optional static adapter. Enter the access token in the UI.

Chat, file, memory document, and goal drafts stay in the connected browser tab.
They survive navigation and reload when session storage is available. Logging
out or rejection of the workspace token clears the draft store. If storage
fills up or is blocked, the app keeps drafts in memory and warns that a reload
can lose them.

Chat checks the original request ID after an ambiguous send. If the server
already accepted it, the conversation resumes tracking its reply. If delivery
cannot be confirmed, sending the unchanged draft again reuses that request ID.
Send follow-ups in Main chat or any side chat while the assistant is working.
The server queues messages in the order it receives them and keeps working as
you switch conversations or reload. Queued messages survive a server restart.
A cancelled reply or a reply that was active when the server stopped needs to
be sent again if you still want an answer.

Use **Add reaction** under a message to choose an emoji. Choose the same emoji
again to remove it. When the assistant reacts, that emoji is its entire reply.
The next queued message proceeds normally. Reactions stay with the message and provide conversational
feedback. Use the approval card to approve an action.

Start a message or sentence with “Deep research on …” or “Research this in
depth” to start a background workflow. It runs two researchers, a verifier
and a writer. The researchers and verifier can search the public web. The
writer uses their results. Each stage uses the configured model budget.
The chat stays available while the team works. Open **View research workflow**
to see progress, cancel, or retry failed stages. Once the team finishes, use
the **Research report** card in chat or Workflows to read the artifact beside
the conversation. The address preserves the open panel across reloads.
Use **Download Markdown report** to save a copy. The same file is in the
workspace's `reports` folder.

Ask for an HTML report in the original request or follow up on a completed
report with “Write it in HTML”. A conversion workflow reads the saved Markdown,
checks the source version and renders a separate HTML file locally. It uses
the full report and makes no additional model calls. Reply to the original
research acknowledgment to select a specific earlier report.

## Editing and discussing artifacts

Open a saved Markdown or HTML file from Files or follow a workspace-relative
link in a chat. Use **Edit** for source text, **Preview** to inspect the draft,
and **Save changes** to update the file. Drafts stay in this browser tab until
saved or discarded. A version check blocks a stale panel from overwriting
newer contents. Download retrieves the saved file.

Select text and choose **Ask agent about selection** to add a quote and its
file path to the current chat draft. From Files and Workflows the destination
is Main chat. Review the draft and send it when ready. Static HTML previews
allow inline styles and embedded raster images. Scripts, active forms,
external resources and navigation are disabled inside the preview.

```text
src/
  app/          App shell, navigation and session wiring
  api/          HTTP client and shared API types
  components/   Shared presentation components
  features/     Chat, memory, workflows, browser, approvals and other screens
  hooks/        Resource loading and action state
  lib/          Formatting and session utilities
  styles/       Global styles
  main.tsx      React entry point
tests/
  acceptance/   Live HTTP clients and server configuration for smoke checks
```

`npm run check` checks application and acceptance-client types. With the API
running, `npm run test:local`, `npm run test:approvals` and
`npm run test:workflows` perform live acceptance checks. They may make model
calls; the approval check performs one explicitly approved public-page click.
Configuration is read from the repository root `.dev.vars`, never Vite's bundle.
No provider writes are made by these smoke checks.
