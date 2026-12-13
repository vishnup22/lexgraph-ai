# ADR-0013: Attorney workspace with deterministic chat routing

- Status: accepted (LEX-010)
- Date: 2026-12-12

## Context

LEX-010 asks for an attorney-first workspace:
- Home, Chat, Matters, Library and Reviews;
- a central chat that routes each request to the right workflow;
- a reader that shows per-paragraph summaries next to the exact original text;
- review actions bound to artifact versions;
- light and dark modes.

The chat must not fabricate answers, validation states or completed workflows. An attorney
must stay in control of what runs.

## Decision

- **Deterministic routing, never a model** (`agents/routing.py`, `POST /api/chat/route`).
  Fixed patterns map a message to research, document summary, brief verification or
  comparison:
  - A message that matches several patterns is not guessed: the attorney chooses.
  - So is a question that also names a workflow ("What is the standard for summary
    judgment?"); research is among the choices.
  - So is a message that matches none and does not read as a research question.
  - Direct requests that LexGraph draft, file or send something ("Draft a memo", "Can you
    file this?") are refused with the reason. They are never approximated by another
    workflow (AGENTS.md §1.12). Questions about drafting or filing are research. A refusal
    still offers research, in case the request was misread.
  - Routing starts nothing. The attorney confirms the routed workflow, or picks another,
    and supplies its inputs (a document, a brief with its classification).
- **No assistant text.** The chat shows the attorney's messages and, for each run a message
  started, the run's status and review state as the server reports them, with a link to the
  result. There is no conversational answer generated in the browser or by the router.
- **Runs stay the unit of work.**
  - A research question is started by the message endpoint, so the run sees the
    conversation.
  - Other workflows are started by their own endpoint. The message then links the run.
    The server checks that the run is in the conversation's matter, that the message's
    author started it, and that no other message links it (unique index, migration 0009).
  - The matter a chat run starts in comes from the conversation record, not the URL.
  - One submission at a time. A run that started but could not be linked is reported with
    a link to it, so a retry does not start a second run.
  - A comparison is computed on demand and is not a run.
- **Review inbox** (`workflows/inbox.py`, `GET /api/inbox`): pending gates of runs waiting
  for approval in the actor's matters, oldest first. It says when there are more than it
  lists. Decisions still go through the gate and review
  services (ADR-0011).
- **Reader with summaries.** Opened from a matter, the reader shows the matter's latest
  summary of the document beside each original paragraph, with its label and review state.
  A summary is shown only when its source hash equals the paragraph's text hash, which the
  reader API now returns. Otherwise the reader says the summary was made from different
  text. Summaries of a rejected or invalidated report are withheld. Each aside is labelled
  with the report's review state.
- **Themes.** Light and dark modes are set by a class on `<html>`, from the saved choice or
  the system preference. In dark mode, status tints become dark tints of the same hue and
  status text a light shade of it, so alerts keep their meaning and contrast.

## Consequences

- Routing quality is limited to its patterns. Unusual phrasing leads to a choice, not a
  wrong run. Pattern coverage is measured only on the synthetic unit cases.
- A run started from chat whose message then fails to record still exists in the matter's
  runs. The chat reports the error; nothing is lost or hidden.
- Memo drafting and matter briefings are not offered. They need new workflows and their own
  evaluation.
