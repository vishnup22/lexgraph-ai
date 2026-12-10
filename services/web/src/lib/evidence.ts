// Evidence ids: "<source>:<key>@<16 hex>#p<ordinal>" with an optional ":<start>-<end>" span.
const EVIDENCE =
  /^(?<paragraph>(?<version>[a-z][a-z0-9_]{1,31}:[a-z0-9][a-z0-9._/-]{0,199}@[0-9a-f]{16})#p[1-9][0-9]{0,5})(?::(?<start>0|[1-9][0-9]{0,6})-(?<end>[1-9][0-9]{0,6}))?$/;

export interface EvidenceRef {
  versionId: string;
  paragraphId: string;
  start: number | null;
  end: number | null;
}

/** Parse an evidence id. Malformed ids return null: they are shown as invalid, never guessed. */
export function parseEvidenceId(id: string): EvidenceRef | null {
  const groups = EVIDENCE.exec(id)?.groups;
  if (!groups?.version || !groups.paragraph) return null;
  const start = groups.start === undefined ? null : Number(groups.start);
  const end = groups.end === undefined ? null : Number(groups.end);
  if (start !== null && end !== null && end <= start) return null;
  return { versionId: groups.version, paragraphId: groups.paragraph, start, end };
}

export function readerHref(ref: EvidenceRef): string {
  const span = ref.start === null ? "" : `&start=${ref.start}&end=${ref.end}`;
  return `#/reader/${encodeURIComponent(ref.versionId)}?p=${encodeURIComponent(ref.paragraphId)}${span}`;
}

export interface Segment {
  text: string;
  kind: "plain" | "citation" | "evidence";
  title?: string;
}

/**
 * Split paragraph text into plain, citation and evidence segments. Spans are offsets into
 * the original text; overlapping or out-of-range spans are dropped rather than adjusted,
 * so the rendered text is always exactly the source text.
 */
export function segment(
  text: string,
  spans: { start: number; end: number; kind: "citation" | "evidence"; title?: string }[],
): Segment[] {
  const ordered = spans
    .filter((s) => s.start >= 0 && s.end <= text.length && s.start < s.end)
    .sort((a, b) => a.start - b.start || b.end - a.end);
  const out: Segment[] = [];
  let cursor = 0;
  for (const span of ordered) {
    if (span.start < cursor) continue; // overlap: keep the earlier span only
    if (span.start > cursor) out.push({ text: text.slice(cursor, span.start), kind: "plain" });
    out.push({ text: text.slice(span.start, span.end), kind: span.kind, title: span.title });
    cursor = span.end;
  }
  if (cursor < text.length) out.push({ text: text.slice(cursor), kind: "plain" });
  return out;
}
