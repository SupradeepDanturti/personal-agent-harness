# Conversations

The chat address identifies the displayed conversation. Archiving the current chat replaces that address with an active fallback when one exists. Opening an archived address displays that conversation read-only; Restore reopens it at the same address. Missing conversations and messages show an unavailable state.

Visible chats revalidate every 2.5 seconds while idle and every 700 milliseconds while a turn is active. Returning focus or visibility revalidates immediately. Hidden pages pause checks, and disconnect removes the chat subscriptions. These intervals exclude request latency. Updates preserve drafts, message identity, older loaded pages and the scroll position of readers away from the end. Up to 1,000 recent messages are revalidated; use Search in this chat to open earlier history.

Search chats filters titles, including the Main chat alias. Search in this chat searches retained message bodies locally and returns up to 50 matches. Opening a match loads at most 50 messages around its ID. History sources offer the same exact-message navigation. History stores only its query and filter in the per-tab draft store and re-reads results when returning.

Reply selects a retained message from either participant. Its ID is stored with the conversation draft and durable turn. Dismiss quote preserves typed text. The server validates the conversation on acceptance and resolves retained content again at dispatch. Cross-conversation references are rejected. If a queued source is removed, the turn fails before model dispatch; persisted previews never contain a copy of removed content. Reply references do not authorize actions.

The authenticated API accepts `replyToMessageId` on `POST /api/chat-turns`. Turn reads expose that ID and a current `replyTo` object, or null for unavailable sources. Scoped reads use `GET /api/chat-sessions/{sessionId}/messages/{messageId}`. Body search uses `GET /api/chat-sessions/{sessionId}/search?q=...`; bounded navigation uses `GET /api/chat-sessions/{sessionId}/messages?around={messageId}`. The Chat route stores a target message ID in its `kind` parameter.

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
