"""Chat routing (LEX-010): which workflow an attorney's chat message asks for.

Deterministic and conservative. Fixed patterns, no model: routing decides which workflow may
run, so it must be predictable and auditable. A message that matches one supported workflow
is routed to it. A message that matches several, a question that also names a workflow, or
a message that matches none and does not read as a research question, is never guessed: the
attorney is offered the choices. A direct request that LexGraph draft, file or send something
is refused with the reason, never approximated by another workflow; research stays on offer
in case the request was misread.
"""

import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class Intent(StrEnum):
    RESEARCH = "research"
    SUMMARIZE = "document_summary"
    VERIFY_BRIEF = "brief_verification"
    COMPARE = "compare"
    UNSUPPORTED = "unsupported"
    CLARIFY = "clarify"


SUPPORTED = (Intent.RESEARCH, Intent.SUMMARIZE, Intent.VERIFY_BRIEF, Intent.COMPARE)
_FLAGS = re.IGNORECASE
_PATTERNS: dict[Intent, re.Pattern[str]] = {
    Intent.SUMMARIZE: re.compile(
        r"\b(summari[sz](e|es|ed|ing)|summary|synopsis|digest|tl;?dr)\b", _FLAGS
    ),
    Intent.COMPARE: re.compile(
        r"\b(compar(e|es|ed|ing|ison)|redline|diff)\b|\bdifferences?\s+between\b", _FLAGS
    ),
    Intent.VERIFY_BRIEF: re.compile(
        r"\b(verify|check|cite[- ]?check|validate|review)\b.{0,60}"
        r"\b(brief|filing|citations?|my\s+draft)\b|\bbrief\s+verification\b",
        _FLAGS,
    ),
}
_QUESTION = re.compile(
    r"\?\s*$|^\s*(what|whether|when|which|who|how|is|are|can|does|do|did|should|must|may"
    r"|find|research|identify|list)\b|\b(case\s*law|precedent|authorit(y|ies)|holding)\b",
    _FLAGS,
)
# A direct request that LexGraph act: an imperative ("Draft a memo", "File this") or a
# request addressed to it ("Can you send this..."). A question *about* drafting or filing
# ("When must a protester file with the GAO?") is research, not a request to act.
_ACTION = (
    r"(draft|write|prepare|compose|file|send|submit|serve|e-?mail|mail|fax|sign)"
    r"(s|ed|ing)?\b"
)
_UNSUPPORTED = re.compile(
    rf"^\W*(please\s+)?{_ACTION}"
    rf"|^\W*(please\s+)?(can|could|would|will)\s+you\s+(please\s+)?{_ACTION}",
    _FLAGS,
)
_UNSUPPORTED_REASON = (
    "LexGraph does not draft, file or send documents. It can research a question, summarize "
    "a decision, verify a brief you supply, or compare two versions of a document."
)


class RouteDecision(BaseModel):
    model_config = ConfigDict(frozen=True)

    intent: Intent
    reason: str
    options: list[Intent]  # what the attorney may choose instead (or must choose from)


def route_message(text: str) -> RouteDecision:
    """The workflow ``text`` asks for, or the choices to offer when that is not clear."""
    supported = [intent for intent, pattern in _PATTERNS.items() if pattern.search(text)]
    if _UNSUPPORTED.search(text):
        if supported:  # e.g. "Draft a memo summarizing ...": offer what LexGraph can do
            return _clarify("LexGraph does not draft, file or send documents.", supported)
        return RouteDecision(
            intent=Intent.UNSUPPORTED, reason=_UNSUPPORTED_REASON, options=[Intent.RESEARCH]
        )
    question = bool(_QUESTION.search(text))
    if len(supported) > 1 or (supported and question):
        # Several workflows match, or a question also names one ("What is the standard
        # for summary judgment?"): never guessed.
        options = [Intent.RESEARCH, *supported] if question else supported
        return _clarify("The message could mean more than one thing.", options)
    if supported:
        return RouteDecision(
            intent=supported[0], reason="Matched the request wording.", options=list(SUPPORTED)
        )
    if question:
        return RouteDecision(
            intent=Intent.RESEARCH, reason="Read as a research question.", options=list(SUPPORTED)
        )
    return _clarify("It is not clear what to run.", list(SUPPORTED))


def _clarify(reason: str, options: list[Intent]) -> RouteDecision:
    return RouteDecision(
        intent=Intent.CLARIFY, reason=f"{reason} Choose what to run.", options=options
    )
