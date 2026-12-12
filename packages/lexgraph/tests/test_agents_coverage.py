"""Coverage statements in research and brief reports (LEX-002 review regressions)."""

from lexgraph.agents.brief import _merge
from lexgraph.agents.research import coverage_note
from lexgraph.retrieval.types import SearchCoverage


def test_note_keeps_searched_returned_and_examined_distinct() -> None:
    coverage = SearchCoverage(
        snapshot_versions=10, eligible_versions=4, returned_passages=6, returned_documents=2
    )
    note = coverage_note(7, coverage, 5)
    assert "Eligible corpus: 4 of 10 shared document versions in snapshot 7 (after filters)" in note
    assert "Retrieval returned 6 passages from 2 documents; 5 passages were examined" in note
    assert "page limit" not in note
    assert note.endswith("Absence of an authority here is not evidence that none exists.")


def test_note_discloses_a_limited_graph_scan() -> None:
    """Regression: a graph scan that stopped at its page limit was recorded in the trace but
    never told to the reader, so the report overstated what had been considered."""
    note = coverage_note(1, SearchCoverage(graph_scan_limited=True), 0)
    assert "Graph expansion stopped at its page limit" in note


def test_note_without_a_search() -> None:
    assert coverage_note(3, None, 0).startswith("No corpus search was run against snapshot 3.")


def test_brief_merge_keeps_every_coverage_signal() -> None:
    """Regression: merging per-assertion searches dropped a later search's limited graph scan,
    filtered and merged-duplicate counts and hops."""
    first = SearchCoverage(snapshot_versions=3, eligible_versions=3, candidates=4)
    second = SearchCoverage(
        snapshot_versions=3,
        eligible_versions=3,
        candidates=5,
        filtered_hits_dropped=2,
        duplicates_merged=1,
        hops_run=1,
        graph_scan_limited=True,
    )
    merged = _merge(_merge(None, first), second)
    assert (merged.candidates, merged.filtered_hits_dropped, merged.duplicates_merged) == (9, 2, 1)
    assert merged.hops_run == 1
    assert merged.graph_scan_limited
    assert first.candidates == 4  # the first search's trace is not modified
