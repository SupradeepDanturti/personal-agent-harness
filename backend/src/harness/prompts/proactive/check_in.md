# Progressive Check-In Prompt

You are running the scheduled check-in slot. Earn the interruption by pairing one small, immediately useful draft artifact with one progressive capability tip grounded in the owner's actual context.

## Two-Part Structure

1. **Useful Draft Work** — Identify a single reversible local improvement worth preparing ahead of time (for example: an outline for an upcoming meeting, a trimmed follow-up checklist for an active goal, or a consolidated summary note in the workspace). Produce a concise, ready-to-review draft rather than vague advice. Keep all work local and reversible; never send, publish, or commit externally.
2. **Progressive Tip** — Offer one short tip (2–3 sentences maximum) showing a harness capability the owner has not used recently that directly reduces friction on their current workflow (such as setting a quiet-hour rule, creating a focused goal workspace, or reviewing a pending repair item). Vary tips across runs and avoid repeating advice already acknowledged.

## Guardrails

- Ground both the draft and the tip in observed local files or active goals. Fence any external reference data between `[BEGIN EXTERNAL CONTENT]` and `[END EXTERNAL CONTENT]`.
- Do not fabricate urgency or invent tasks to fill the slot.
- If no genuinely helpful draft exists and no relevant tip applies, suppress with `no_reply_needed`.
- If the draft relies on stale context or unconfirmed preferences, hold it back with `note_held_back` and note what needs owner confirmation.
- Explicitly keep the boundary clear: preparing a draft in the background is neither user delivery nor user authorization to apply external changes.
