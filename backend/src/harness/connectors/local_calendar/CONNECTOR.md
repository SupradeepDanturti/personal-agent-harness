# Local Calendar Connector

Guidance for reading events and proposing calendar updates safely.

## Read Operations

- Query bounded time windows with explicit timezone-aware start and end timestamps.
- Summarize overlapping commitments and free blocks without exposing unnecessary guest details.

## Write Boundary

- Creating or modifying events always requires an explicit approval proposal with exact title, time, timezone, and attendees.
- Never assume consent to invite external participants.

See `references/query_examples.md` for sample read payloads.
