from datetime import date

import pytest

from lexgraph.citations.extract import (
    Citation,
    extract_citations,
    parse_decision_date,
)
from lexgraph.citations.patterns import CitationKind
from lexgraph.common.limits import MAX_DOCUMENT_CHARS


def only(text: str) -> Citation:
    citations = extract_citations(text)
    assert len(citations) == 1, citations
    return citations[0]


class TestGaoDecisions:
    def test_full_citation(self) -> None:
        text = "See Alpha, B‐900010, B‐900010.2, Jan. 5, 2025, 2025 CPD ¶ 12 at 4."
        citation = only(text)
        assert citation.kind is CitationKind.GAO_DECISION
        assert citation.key == "gao:b-900010"
        assert citation.b_numbers == ("B-900010", "B-900010.2")
        assert citation.decision_date == date(2025, 1, 5)
        assert citation.cpd == "2025 CPD ¶ 12"
        assert citation.pinpoint == "4"
        assert citation.warnings == ()
        assert text[citation.start : citation.end] == citation.raw
        assert citation.raw.startswith("B‐900010")
        assert citation.raw.endswith("at 4")

    def test_bare_b_number(self) -> None:
        citation = only("File: B-900001.2")
        assert (citation.key, citation.decision_date, citation.cpd) == (
            "gao:b-900001.2",
            None,
            None,
        )

    def test_full_month_name_and_et_al(self) -> None:
        citation = only("B-900030 et al., September 12, 2025, 2025 CPD ¶ 301")
        assert citation.decision_date == date(2025, 9, 12)
        assert citation.raw.endswith("301")

    def test_pre_2000_cpd_volume_is_not_year_checked(self) -> None:
        citation = only("B-900040, Mar. 2, 1992, 92-1 CPD ¶ 230 at 3")
        assert citation.cpd == "92-1 CPD ¶ 230"
        assert citation.warnings == ()

    def test_inconsistencies_are_flagged_not_corrected(self) -> None:
        mismatch = only("B-900050, Feb. 2, 2024, 2023 CPD ¶ 7")
        assert mismatch.warnings == ("CPD year differs from decision year",)
        assert mismatch.cpd == "2023 CPD ¶ 7"
        impossible = only("B-900060, Feb. 30, 2024, 2024 CPD ¶ 7")
        assert impossible.decision_date is None
        assert impossible.warnings == ("invalid decision date",)
        pin_only = only("B-900070 at 5")
        assert pin_only.warnings == ("pinpoint without CPD reference",)

    @pytest.mark.parametrize(
        "text", ["B-12345", "B-1234567", "AB-900001", "B-900001x", "B-900001.2345"]
    )
    def test_non_b_numbers_are_ignored(self, text: str) -> None:
        assert [c.kind for c in extract_citations(text)] == []


class TestRegulationsAndStatutes:
    @pytest.mark.parametrize(
        ("text", "kind", "key"),
        [
            ("FAR 15.404-1(a)(2)", CitationKind.FAR, "far:15.404-1(a)(2)"),
            ("FAR § 16.505", CitationKind.FAR, "far:16.505"),
            ("FAR part 15", CitationKind.FAR, "far:15"),
            ("FAR subpart 8.4", CitationKind.FAR, "far:8.4"),
            ("FAR clause 52.212-4", CitationKind.FAR, "far:52.212-4"),
            ("DFARS 215.404-1", CitationKind.DFARS, "dfars:215.404-1"),
            ("48 C.F.R. § 15.308", CitationKind.FAR, "far:15.308"),
            ("48 C.F.R. § 252.225-7001", CitationKind.DFARS, "dfars:252.225-7001"),
            ("13 C.F.R. § 121.103(h)", CitationKind.CFR, "cfr:13/121.103(h)"),
            ("31 U.S.C. § 3554(b)(1)", CitationKind.USC, "usc:31/3554(b)(1)"),
            ("41 U.S.C. §§ 3301", CitationKind.USC, "usc:41/3301"),
            ("10 U.S.C.A. § 3204", CitationKind.USC, "usc:10/3204"),
        ],
    )
    def test_forms(self, text: str, kind: CitationKind, key: str) -> None:
        citation = only(text)
        assert (citation.kind, citation.key) == (kind, key)

    def test_cfr_without_periods_is_not_recognized(self) -> None:
        assert extract_citations("2 CFR part 200") == []

    def test_trailing_open_parenthesis_is_excluded(self) -> None:
        assert only("FAR 16.505(a)(10)(").key == "far:16.505(a)(10)"

    def test_out_of_range_parts_are_flagged(self) -> None:
        assert only("FAR 99.1").warnings == ("FAR part 99 is out of range",)
        assert only("DFARS 15.1").warnings == ("DFARS part 15 is out of range",)


class TestReporters:
    def test_reporter_with_pin_and_court(self) -> None:
        citations = extract_citations(
            "123 Fed. Cl. 456, 460 (2015), aff'd, 789 F.3d 1012 (Fed. Cir. 2016)"
        )
        assert [(c.key, c.pinpoint, c.year) for c in citations] == [
            ("rptr:fed-cl/123/456", "460", 2015),
            ("rptr:f3d/789/1012", None, 2016),
        ]

    @pytest.mark.parametrize(
        ("reporter", "key"),
        [
            ("Fed. Cl.", "fed-cl"),
            ("Cl. Ct.", "cl-ct"),
            ("Ct. Cl.", "ct-cl"),
            ("F.4th", "f4th"),
            ("F.3d", "f3d"),
            ("F.2d", "f2d"),
            ("F. Supp.", "f-supp"),
            ("F. Supp. 2d", "f-supp-2d"),
            ("F. Supp. 3d", "f-supp-3d"),
            ("U.S.", "us"),
            ("S. Ct.", "s-ct"),
        ],
    )
    def test_every_reporter_alternative_maps_to_a_key(self, reporter: str, key: str) -> None:
        assert only(f"12 {reporter} 345").key == f"rptr:{key}/12/345"

    def test_reporter_without_parenthetical(self) -> None:
        assert only("see 45 F.4th 1100").key == "rptr:f4th/45/1100"

    def test_usc_is_not_mistaken_for_us_reports(self) -> None:
        assert only("31 U.S.C. § 3553").kind is CitationKind.USC


class TestRecordAndShortForms:
    def test_record_citations(self) -> None:
        citations = extract_citations(
            "AR, Tab 2.35, Instructions & Evaluation at 3; COS at 8-9; Supp. COS at 1; "
            "Intervenor Comments at 1-5; Protest at 15."
        )
        assert [(c.key, c.pinpoint) for c in citations] == [
            ("record:AR/tab-2.35", "3"),
            ("record:COS", "8-9"),
            ("record:Supp. COS", "1"),
            ("record:Intervenor Comments", "1-5"),
            ("record:Protest", "15"),
        ]

    def test_id_resolves_to_nearest_full_citation(self) -> None:
        citations = extract_citations("COS at 3. Id. at 4. See B-900010. Id.; id. at 2.")
        ids = [c for c in citations if c.kind is CitationKind.ID]
        assert [(c.key, c.pinpoint, c.antecedent_index) for c in ids] == [
            ("record:COS", "4", 0),
            ("gao:b-900010", None, 2),
            ("gao:b-900010", "2", 2),
        ]

    def test_id_without_antecedent_is_unresolved(self) -> None:
        citation = only("Id. at 7.")
        assert citation.key is None
        assert citation.antecedent_index is None
        assert citation.warnings == ("Id. has no antecedent citation",)

    def test_overlap_keeps_earliest_longest_match(self) -> None:
        # Known limitation (PLAN.md risk R-3): an authority named inside a record citation's
        # description is not reported separately. Re-evaluate against the real corpus in WP08.
        citation = only("AR, Tab 12, B-900010 Decision at 3")
        assert (citation.kind, citation.key, citation.pinpoint) == (
            CitationKind.RECORD,
            "record:AR/tab-12",
            "3",
        )

    def test_record_description_stops_at_periods(self) -> None:
        assert only("AR, Tab 4, FAR 15.404 Analysis at 2").key == "far:15.404"

    @pytest.mark.parametrize("text", ["The bid. paid. valid.", "Protest at the time.", ""])
    def test_no_false_positives(self, text: str) -> None:
        assert extract_citations(text) == []


class TestInputHandling:
    def test_spans_are_original_offsets_after_normalization(self) -> None:
        text = "  Text\u200b with  B‐900001.2\n and FAR 15.305."
        for citation in extract_citations(text):
            assert text[citation.start : citation.end] == citation.raw

    def test_oversized_input_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="exceeds"):
            extract_citations("x" * (MAX_DOCUMENT_CHARS + 1))

    def test_pathological_input_is_fast(self) -> None:
        text = ("B-900001, " * 2000) + ("1 F.3d " * 2000) + ("AR, Tab 1, " * 2000)
        assert len(extract_citations(text)) > 0

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("Mar. 13, 2024", date(2024, 3, 13)),
            ("September 12, 2025", date(2025, 9, 12)),
            ("Sept. 1, 2020", date(2020, 9, 1)),
            ("Feb. 29, 2023", None),
            ("Foo. 1, 2020", None),
            ("13 March 2024", None),
        ],
    )
    def test_parse_decision_date(self, text: str, expected: date | None) -> None:
        assert parse_decision_date(text) == expected
