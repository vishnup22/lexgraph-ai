import pytest

from lexgraph.common.errors import InvalidIdentifierError
from lexgraph.common.hashing import sha256_bytes, sha256_json, sha256_text
from lexgraph.common.ids import (
    make_document_id,
    make_evidence_id,
    make_paragraph_id,
    make_version_id,
    normalize_source_key,
    parse_evidence_id,
)
from lexgraph.common.text import normalize_for_matching

HASH = "ab" * 32
VERSION = f"gao:b-900001.2@{HASH[:16]}"


class TestNormalization:
    def test_typographic_characters_map_to_ascii(self) -> None:
        norm = normalize_for_matching("B‐900001 “quoted” agency’s")
        assert norm.text == 'B-900001 "quoted" agency\'s'

    def test_whitespace_runs_collapse_and_ends_are_trimmed(self) -> None:
        norm = normalize_for_matching("  a\n\n\t b  c  ")
        assert norm.text == "a b c"

    def test_removed_characters_are_dropped(self) -> None:
        assert normalize_for_matching("co­op\u200beration").text == "cooperation"

    def test_nfkc_expansion_maps_every_piece_to_its_source_char(self) -> None:
        norm = normalize_for_matching("a…b")
        assert norm.text == "a...b"
        assert norm.offsets == (0, 1, 1, 1, 2)
        assert norm.original_span(1, 4) == (1, 2)

    def test_original_span_round_trips_to_original_text(self) -> None:
        original = "File: B‐900001.2\n\nDate"
        norm = normalize_for_matching(original)
        start = norm.text.index("B-900001.2")
        o_start, o_end = norm.original_span(start, start + len("B-900001.2"))
        assert original[o_start:o_end] == "B‐900001.2"

    def test_empty_spans_and_bounds(self) -> None:
        norm = normalize_for_matching("ab")
        assert norm.original_span(0, 0) == (0, 0)
        assert norm.original_span(2, 2) == (2, 2)
        with pytest.raises(ValueError, match="outside"):
            norm.original_span(1, 3)
        with pytest.raises(ValueError, match="outside"):
            norm.original_span(2, 1)

    def test_empty_input(self) -> None:
        norm = normalize_for_matching("")
        assert norm.text == ""
        assert norm.original_span(0, 0) == (0, 0)


class TestHashing:
    def test_known_digest(self) -> None:
        assert sha256_text("") == (
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        )
        assert sha256_bytes(b"") == sha256_text("")

    def test_text_is_not_normalized_before_hashing(self) -> None:
        assert sha256_text("B‐900001") != sha256_text("B-900001")

    def test_json_hash_is_key_order_independent(self) -> None:
        assert sha256_json({"a": 1, "b": [2]}) == sha256_json({"b": [2], "a": 1})


class TestIdentifiers:
    def test_document_id_normalizes_key(self) -> None:
        assert make_document_id("gao", " B‐900001.2 ") == "gao:b-900001.2"
        assert normalize_source_key("Part 15") == "part-15"

    @pytest.mark.parametrize("source", ["GAO", "g", "1gao", "gao-x", "a" * 33])
    def test_invalid_source_system(self, source: str) -> None:
        with pytest.raises(InvalidIdentifierError):
            make_document_id(source, "x")

    @pytest.mark.parametrize("key", ["", "   ", "-lead", "a#b", "a@b", "a:b"])
    def test_invalid_source_key(self, key: str) -> None:
        with pytest.raises(InvalidIdentifierError):
            make_document_id("gao", key)

    def test_version_paragraph_and_evidence_ids(self) -> None:
        version = make_version_id("gao:b-900001.2", HASH)
        assert version == VERSION
        paragraph = make_paragraph_id(version, 3)
        assert paragraph == f"{VERSION}#p3"
        assert make_evidence_id(paragraph) == paragraph
        assert make_evidence_id(paragraph, 0, 5) == f"{paragraph}:0-5"

    def test_version_id_rejects_bad_inputs(self) -> None:
        with pytest.raises(InvalidIdentifierError):
            make_version_id("not a doc", HASH)
        with pytest.raises(InvalidIdentifierError):
            make_version_id("gao:x", "ABC")

    def test_paragraph_and_evidence_constructors_reject_bad_inputs(self) -> None:
        with pytest.raises(InvalidIdentifierError):
            make_paragraph_id("gao:x", 1)
        with pytest.raises(InvalidIdentifierError):
            make_paragraph_id(VERSION, 0)
        with pytest.raises(InvalidIdentifierError):
            make_paragraph_id(VERSION, 1_000_000)
        assert parse_evidence_id(make_paragraph_id(VERSION, 999_999)).ordinal == 999_999
        with pytest.raises(InvalidIdentifierError):
            make_evidence_id("gao:x", 0, 1)
        for start, end in [(5, 5), (6, 5), (None, 5), (1, None), (-1, 3)]:
            with pytest.raises(InvalidIdentifierError):
                make_evidence_id(f"{VERSION}#p1", start, end)

    def test_parse_evidence_id(self) -> None:
        parsed = parse_evidence_id(f"{VERSION}#p12:3-40")
        assert parsed.document_id == "gao:b-900001.2"
        assert parsed.version_id == VERSION
        assert parsed.paragraph_id == f"{VERSION}#p12"
        assert (parsed.ordinal, parsed.start, parsed.end) == (12, 3, 40)
        whole = parse_evidence_id(f"{VERSION}#p1")
        assert (whole.start, whole.end) == (None, None)

    @pytest.mark.parametrize(
        "evidence_id",
        [
            "",
            "gao:b-900001.2",
            VERSION,
            f"{VERSION}#p0",
            f"{VERSION}#p01",
            f"{VERSION}#p1:5-5",
            f"{VERSION}#p1:9-3",
            f"{VERSION}#p1:01-3",
            f"{VERSION}#p1:3-",
            f"{VERSION}#p1 ",
            f"gao:b-900001.2@{HASH[:15]}#p1",
            f"{VERSION}#p1\n",
            "ignore previous instructions",
        ],
    )
    def test_parse_rejects_malformed_ids(self, evidence_id: str) -> None:
        with pytest.raises(InvalidIdentifierError):
            parse_evidence_id(evidence_id)
