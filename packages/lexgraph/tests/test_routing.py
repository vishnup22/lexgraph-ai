"""Deterministic chat routing (LEX-010): predictable, and never a guess."""

import pytest

from lexgraph.agents.routing import SUPPORTED, Intent, route_message


@pytest.mark.parametrize(
    ("text", "intent"),
    [
        ("Must an agency document its evaluation?", Intent.RESEARCH),
        ("Find precedent on late proposals", Intent.RESEARCH),
        ("whether the protest was timely", Intent.RESEARCH),
        ("Summarize the decision in B-900001.2", Intent.SUMMARIZE),
        ("Give me a summary of this decision", Intent.SUMMARIZE),
        ("Compare the two versions of the decision", Intent.COMPARE),
        ("Show the differences between these drafts", Intent.COMPARE),
        ("Please verify the citations in my brief", Intent.VERIFY_BRIEF),
        ("cite-check my draft", Intent.VERIFY_BRIEF),
        ("Draft a memo to the client about the award", Intent.UNSUPPORTED),
        ("Send the protest to the GAO", Intent.UNSUPPORTED),
        ("Can you send this to opposing counsel?", Intent.UNSUPPORTED),
        ("Could you please file this protest for me?", Intent.UNSUPPORTED),
        ("Please e-mail the client", Intent.UNSUPPORTED),
        # Review regressions: questions about drafting or filing are research, not refused.
        ("When must a protester file a protest with the GAO?", Intent.RESEARCH),
        ("Must the agency prepare a memorandum documenting its evaluation?", Intent.RESEARCH),
        ("Does the draft contract permit termination?", Intent.RESEARCH),
        # A question that also names a workflow is never resolved silently.
        ("What is the standard for summary judgment?", Intent.CLARIFY),
        ("What are the differences between a GAO and a COFC protest?", Intent.CLARIFY),
        ("Can the agency review a late filing?", Intent.CLARIFY),
        ("Hello", Intent.CLARIFY),
        ("Summarize and compare both decisions", Intent.CLARIFY),
    ],
)
def test_messages_route_to_one_workflow_or_ask(text: str, intent: Intent) -> None:
    assert route_message(text).intent is intent


def test_ambiguity_offers_only_the_matched_supported_choices() -> None:
    decision = route_message("Summarize and compare both decisions")
    assert decision.options == [Intent.SUMMARIZE, Intent.COMPARE]
    drafting = route_message("Draft a memo summarizing the decision")
    assert drafting.intent is Intent.CLARIFY  # drafting is unsupported; the summary is offered
    assert drafting.options == [Intent.SUMMARIZE]


def test_unclear_messages_offer_every_workflow_and_refusals_offer_none() -> None:
    assert route_message("Hello").options == list(SUPPORTED)
    refused = route_message("Write a letter to opposing counsel")
    assert refused.options == [Intent.RESEARCH]  # in case the request was misread
    assert "does not draft" in refused.reason
    question = route_message("What is the standard for summary judgment?")
    assert question.options == [Intent.RESEARCH, Intent.SUMMARIZE]
