# Calendar Query Examples

## Read Next 24 Hours

Use `calendar_read` with explicit ISO 8601 bounds:

```json
{
  "start": "2026-01-15T00:00:00-05:00",
  "end": "2026-01-16T00:00:00-05:00"
}
```

## Propose New Event

Use `propose_action` with `kind: "calendar.create"` and include title, start, end, and timeZone for owner review.
