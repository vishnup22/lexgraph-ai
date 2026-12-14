# Threat model (LEX-012)

Scope: the code in this repository and the local Compose stack. There is no cloud
deployment (OPEN-7), so hosting, network and identity-provider threats are listed as
requirements, not as controls. Review this file when a hosting, model or data decision is
made.

## What is protected

| Asset | Why it matters |
|---|---|
| Uploaded briefs, questions, matter context, conversations | May be privileged or confidential |
| Attorney decisions and the audit log | Evidence of who approved what |
| The corpus and its provenance | Every assertion rests on it |
| Credentials, sessions, MCP tokens, provider keys | Give access to everything above |
| Model budget | Spending |

## Who might attack, and from where

- An outsider who can reach the web proxy.
- A signed-in user of another firm (tenant), or of the same firm but not of the matter.
- A document author: text in uploads and corpus documents is untrusted, and may try to
  instruct a model.
- A model: its output is untrusted, whether wrong or manipulated.
- An MCP client holding a valid, limited token.
- An operator's mistake, such as development settings in production.

Not covered: an attacker with administrator access to the database or host, and a
compromised model provider (both need hosting and vendor controls).

## Threats and controls

| Threat | Control in code | Residual risk |
|---|---|---|
| Password guessing | Account lockout after 5 failures; per-client rate limit; the same error whether or not the account exists | The rate limiter is per process: a multi-replica deployment needs a shared one |
| Session theft or forgery | 256-bit random tokens stored only as hashes; HttpOnly, SameSite=Strict, Secure cookies; 8-hour life; CSRF header on every change | No single sign-on or second factor |
| Reading another tenant's or matter's data | Every read and write checks tenant and matter membership on the server; "not found" whether missing or forbidden | Checks are in application code; there is no PostgreSQL row-level security as a second layer |
| Access after revocation | Membership is re-checked before every step, retrieval, model call and stored output | A model request already sent cannot be recalled |
| Non-public text reaching the shared corpus | PUBLIC-only on every write, read, index and graph view | — |
| Export-controlled data | Refused by policy for every operation; an upload must declare its classification | The declaration is the user's: content is not scanned |
| Malformed or disguised uploads | Quarantine: control characters, encoding damage, invisible characters that reorder the displayed text, and PDF, ZIP/Office or RTF content are refused before anything is stored | Text only; there is no malware scanning because no file is ever opened |
| Oversized requests | 2 MiB body limit in the API and the proxy; 256 KiB for `/mcp`; length limits on each field | — |
| Text that cannot be stored (NUL) | Refused as invalid input; in a workflow it uses a bounded number of retries | — |
| Prompt injection | Evidence is delimited as data; tool permissions, budgets and gates are enforced in code; quotations are verified verbatim; only an attorney can approve | A model can still be misled into a wrong draft: verification and the attorney are the defence |
| Fabricated authorities or quotations | Deterministic citation and quotation checks; positive statuses need verified support | Support verdicts come from a model and are NOT YET MEASURED |
| Runaway spending | Per-run budgets under deployment and hard ceilings; bounded passes and retries; a failed attempt keeps what it spent | No per-tenant spending limit |
| Audit tampering | `audit_log` refuses updates and deletes; records are written with the action they describe | A database owner can bypass triggers: ship logs to separate storage |
| Audit flooding | Refusals are itemized up to 30 per user and minute, then counted; none is uncounted | Other audited actions are limited only by what a user may do. Guessed MCP tokens belong to no tenant and appear only in the database |
| Privileged text in logs | Exceptions are logged without messages; request logs (API and proxy) leave out query strings; the proxy's error log is off for the API; validation errors do not echo input; PostgreSQL logs no error details (`log_error_verbosity=terse`) | Run errors are stored in the database and shown to the matter's members |
| SQL injection | Parameterized queries only | — |
| Script injection in the UI | React escaping; Content-Security-Policy without inline script; no HTML rendering of stored text | — |
| MCP token misuse | Tokens are hashed, expire, are limited to one matter and named read-only tools, and are re-checked on every call | The rate limiter is per process |
| Vulnerable dependencies | `pip-audit` and `gitleaks` in CI; pinned action commits; lock files | Container base images are not scanned |
| Development settings in production | With `LEXGRAPH_ENV=production` the service refuses to start with insecure cookies or the published development credentials | Other weak secrets are not detected |

## Before a pilot

1. Decide hosting (OPEN-7), then: TLS, private network, managed secrets, backups with a
   tested restore, log shipping, image scanning and a shared rate limiter.
2. Decide model providers (OPEN-6): data-retention and training terms for privileged text.
3. Consider single sign-on with a second factor, and row-level security.
4. Commission an independent penetration test. The reviews recorded in `REMEDIATION.md` are
   not one.
