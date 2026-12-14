# ADR-0015: Upload quarantine, audit limits and log hygiene

- Status: accepted (LEX-012)
- Date: 2026-12-13

## Context

Before a pilot the platform must hold up against malformed input, floods of refused
requests and operator mistakes, and must not leak privileged text. Testing the existing code
showed that:
- a NUL character in any text field caused a 500, and the database driver's message, which
  quotes the text, went to the server log;
- a model output containing NUL could not be stored, and its run was repeated without end;
- every refused request wrote an audit row, without limit;
- a failed step attempt forgot the model calls it had made.

## Decision

- **Quarantine means refuse and describe, not store.** `policy/uploads.py` refuses uploads
  that are damaged or are not text. The refusal and its audit record carry the reasons, the
  SHA-256 and the size, never the content. Storing refused files would create a second
  collection of possibly privileged data that nobody reviews. Nothing is repaired silently.
- **Audit limits count; they never drop.** An atomic counter per tenant, actor and minute
  (`denial_windows`) records every refusal. The first 30 are itemized, one record marks the
  limit, and the rest are only counted. Administrators see both for their own tenant. Only
  refusals are limited. Refused MCP calls with an invalid token belong to no tenant: they
  are recorded and counted, but no page shows them; an operator reads them in the database.
- **Exceptions are logged as type and stack, without the message.** Driver and validation
  errors quote their input. This costs some debugging detail; the correlation id and stack
  remain. Request logs leave out query strings in the API and the proxy. nginx adds the full
  request line to every upstream error and offers no other format, so its error log is off
  for `/api/`; the access log still shows the 502 or 504.
- **Validation errors do not echo the input.**
- **NUL is refused centrally**, in `persistence/database.py`, as `InvalidTextError`, and
  before JSON reaches the server: PostgreSQL quotes a rejected document in its own log.
  The server also runs with `log_error_verbosity=terse`, because constraint violations quote
  the failing row in the same way. Production must set it (`DEPLOYMENT.md`).
- **Failed attempts keep their budget and model calls**, and a failure to store an output
  is a counted attempt.
- **Production refuses development settings** at startup.
- **Line endings are LF in the repository** (`.gitattributes`). Fixtures are exempt: source
  text is immutable.

## Consequences

- A retried step has less budget left than before, so a run near its limit can now stop
  where it previously overspent.
- Text containing U+061C, U+200F, U+202B, U+202D, U+202E or U+2067 is refused. All but
  U+202D made Chromium display the stored "100 - 200" as "200 - 100"; U+202D does the same
  to right-to-left text. A genuine Hebrew or Arabic document that uses these marks is
  refused too. Right-to-left letters themselves are accepted, and can also reorder the
  numbers next to them.
- The login and MCP rate limiters stay in-process. A shared limiter depends on the hosting
  decision (OPEN-7).
