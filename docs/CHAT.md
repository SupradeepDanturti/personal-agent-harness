# Conversations

The chat address identifies the displayed conversation. Archiving the current chat replaces that address with an active fallback when one exists. Opening an archived address displays that conversation read-only; Restore reopens it at the same address. Missing conversations and messages show an unavailable state.

Each message starts or joins the queue immediately. When another message is waiting, the selected model can group one compatible follow-up from the same conversation and model. Both messages keep their own IDs and link to the shared response. The agent checks before starting, before changing state and before publishing. Attachments, explicit replies, research workflows and ambiguous requests stay separate.

A clear destination correction can redirect an action before it starts. After an attempted write the agent reports the outcome and asks before making a corrective change. The original approval remains specific to its original payload. Check pending approvals before accepting one. If the server restarts during an action, the app marks the interrupted request and any claimed follow-up for review without automatically repeating the write.

Visible chats revalidate every 2.5 seconds while idle and every 700 milliseconds while a turn is active. Returning focus or visibility revalidates immediately. Hidden pages pause checks, and disconnect removes the chat subscriptions. These intervals exclude request latency. Updates preserve drafts, message identity, older loaded pages and the scroll position of readers away from the end. Up to 1,000 recent messages are revalidated; use Search in this chat to open earlier history.

Search chats filters titles, including the Main chat alias. Search in this chat searches retained message bodies locally and returns up to 50 matches. Opening a match loads at most 50 messages around its ID. History sources offer the same exact-message navigation. History stores only its query and filter in the per-tab draft store and re-reads results when returning.

Reply selects a retained message from either participant. Highlight text within one message before choosing Reply to quote just that passage (up to 1,800 characters). An empty selection or one extending outside the message uses the full message. Its ID and optional excerpt are stored with the conversation draft and durable turn. Dismiss quote preserves typed text. The server validates the conversation on acceptance and resolves retained content again at dispatch. Cross-conversation references are rejected. If a queued source is removed, the turn fails before model dispatch; persisted previews never contain a copy of removed content. Reply references do not authorize actions.

The authenticated API accepts `replyToMessageId` and optional `replyExcerpt` on `POST /api/chat-turns`. Turn reads expose that ID and a current `replyTo` object, or null for unavailable sources. Scoped reads use `GET /api/chat-sessions/{sessionId}/messages/{messageId}`. Body search uses `GET /api/chat-sessions/{sessionId}/search?q=...`; bounded navigation uses `GET /api/chat-sessions/{sessionId}/messages?around={messageId}`. The Chat route stores a target message ID in its `kind` parameter.

## Commands and dictation

Use the slash button or Alt + / in chat to find commands. A plain slash in
the composer stays in the draft. Press Alt + Shift with M for the composer,
J to find a chat, F to search the open chat or S to open settings. Escape
dismisses the picker. All commands have clickable alternatives.

The microphone opens a disclosure before recording. Start dictation relies on
the browser's speech recognition service, which may process audio remotely.
Review and edit the transcript before inserting it at the current selection.
The app stores no audio. Sending remains a separate action. Browser support,
microphone permissions and network availability may limit recognition.
## Attachments

Attach file accepts UTF-8 text, Markdown (`.md` or `.markdown`), CSV and JSON. Attach workspace file browses the confined workspace. Up to three files may accompany a turn, with an 8 KiB combined limit; empty files, binary text and other formats are rejected. Selected contents enter that turn as untrusted quoted data, without a host path. File selection prepares a reference but never sends a chat message. Removing a reference leaves typed text intact. An attachment-only Send uses the explicit prompt "Please review the attached files."

Uploads use idempotent request IDs and server-managed, conversation-scoped references. Drafts and durable turns retain only `attachmentIds`; browser storage contains no file contents or previews. The server validates reference ownership and total size before accepting a turn. Workspace references bind a SHA-256 digest and are read again at dispatch; a changed or inaccessible source fails explicitly rather than substituting another revision. Retry and restart keep the original reference identity. Forgotten exact claims and deleted source messages remove matching attachment copies. Unused files can be removed from their draft. The workspace retains at most 1,000 attachment references.

The immediate chat turn and its research stages revalidate the selected references at dispatch. Unrelated background tasks do not receive attachments.

Attachment preparation uses authenticated `POST /api/chat-sessions/{sessionId}/attachments` with `{requestId,name,content}` for local text or `{requestId,path}` for a confined workspace file. The scoped `GET .../attachments/{attachmentId}` revalidates the source and provides a bounded text preview; `DELETE` removes its retained copy. `POST /api/chat-turns` accepts `attachmentIds`. Turn reads expose the same IDs and current metadata, with an explicit unavailable state after removal.

## Using decisions from other chats

Ask about a prior decision by topic, for example “Which venue did we settle on for Cedar Quill?” The assistant can search the retained messages in this workspace from main chat or another side chat. Recent conversation and automatically matched message excerpts stay scoped to the current chat. Shared workspace memories and documents remain available.

The assistant can look up a relevant passage and cite its conversation. Select a Source button to open the original message. A chat title or quoted passage provides context only and cannot authorize an action. If two decisions conflict, the assistant should prefer an explicit correction or ask which decision applies. Deleted or retired sources cannot be opened through a citation.
