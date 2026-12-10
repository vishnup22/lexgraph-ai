import { describe, expect, it } from "vitest";
import { parseEvidenceId, readerHref, segment } from "./evidence";

const PARA = "gao:b-900010@0123456789abcdef#p4";

describe("parseEvidenceId", () => {
  it("parses paragraph and span ids", () => {
    expect(parseEvidenceId(PARA)).toEqual({
      versionId: "gao:b-900010@0123456789abcdef",
      paragraphId: PARA,
      start: null,
      end: null,
    });
    expect(parseEvidenceId(`${PARA}:0-12`)?.end).toBe(12);
  });

  it.each(["", "not-an-id", `${PARA}:5-5`, `${PARA}:9-3`, "gao:x@0123#p1", `${PARA}#p2`])(
    "rejects %s",
    (id) => {
      expect(parseEvidenceId(id)).toBeNull();
    },
  );

  it("builds encoded reader links", () => {
    const ref = parseEvidenceId(`${PARA}:1-2`);
    expect(ref && readerHref(ref)).toBe(
      "#/reader/gao%3Ab-900010%400123456789abcdef?p=gao%3Ab-900010%400123456789abcdef%23p4&start=1&end=2",
    );
  });
});

describe("segment", () => {
  it("preserves the exact source text", () => {
    const text = "See FAR 15.305(a) and B-900010.";
    const parts = segment(text, [
      { start: 22, end: 30, kind: "citation" },
      { start: 4, end: 17, kind: "citation" },
      { start: 10, end: 20, kind: "evidence" }, // overlaps: dropped
      { start: 25, end: 99, kind: "evidence" }, // out of range: dropped
    ]);
    expect(parts.map((p) => p.text).join("")).toBe(text);
    expect(parts.filter((p) => p.kind === "citation").map((p) => p.text)).toEqual([
      "FAR 15.305(a)",
      "B-900010",
    ]);
  });

  it("returns one plain segment without spans", () => {
    expect(segment("abc", [])).toEqual([{ text: "abc", kind: "plain" }]);
  });
});
