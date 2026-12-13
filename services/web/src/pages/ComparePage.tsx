import { Section, ErrorText } from "../components/ui";
import { api } from "../lib/api";
import type { AlignedParagraph, ChangeKind } from "../lib/types";
import { useAsync } from "../lib/useAsync";

const STYLE: Record<ChangeKind, string> = {
  same: "",
  changed: "bg-amber-50",
  added: "bg-green-100",
  removed: "bg-red-50",
  moved: "bg-sky-100",
};

/** Deterministic comparison of two documents (no model): what changed, paragraph by
 * paragraph, with word-level differences. */
export function ComparePage({ left, right }: { left: string; right: string }) {
  const result = useAsync(() => api.compare(left, right), `compare:${left}:${right}`);
  const data = result.data;
  if (!data) return <ErrorText error={result.error} />;
  const reader = (versionId: string, id: string | null) =>
    id ? `#/reader/${encodeURIComponent(versionId)}?p=${encodeURIComponent(id)}` : undefined;
  return (
    <div>
      <h1 className="text-xl font-semibold">Comparison</h1>
      <p className="text-sm text-stone-600">
        Computed deterministically from the original texts; no model is involved.{" "}
        {data.same_document ? "Two versions of one document." : "Two different documents."}
      </p>
      <p className="mt-1 text-sm" data-testid="compare-counts">
        {Object.entries(data.counts)
          .map(([kind, n]) => `${n} ${kind}`)
          .join(" · ")}
      </p>
      <Section title="Paragraphs">
        <ol className="space-y-2">
          {data.paragraphs.map((p, i) => (
            <li key={i} className={`rounded border p-2 text-sm ${STYLE[p.change]}`}>
              <ParagraphChange
                paragraph={p}
                leftHref={reader(data.left_version_id, p.left_id)}
                rightHref={reader(data.right_version_id, p.right_id)}
              />
            </li>
          ))}
        </ol>
      </Section>
    </div>
  );
}

function ParagraphChange({
  paragraph,
  leftHref,
  rightHref,
}: {
  paragraph: AlignedParagraph;
  leftHref: string | undefined;
  rightHref: string | undefined;
}) {
  return (
    <>
      <p className="text-xs">
        <span className="font-medium">{paragraph.change}</span>
        {leftHref && (
          <a className="ml-2 underline" href={leftHref}>
            earlier ¶{paragraph.left_ordinal}
          </a>
        )}
        {rightHref && (
          <a className="ml-2 underline" href={rightHref}>
            later ¶{paragraph.right_ordinal}
          </a>
        )}
      </p>
      {paragraph.diff_omitted && (
        <p className="text-xs">Too long to diff here: open both originals.</p>
      )}
      {paragraph.segments.length > 0 && (
        <p className="mt-1 leading-relaxed">
          {paragraph.segments.map((s, i) =>
            s.op === "equal" ? (
              <span key={i}>{s.text}</span>
            ) : s.op === "insert" ? (
              <ins key={i} className="bg-green-100 no-underline">
                {s.text}
              </ins>
            ) : (
              <del key={i} className="bg-red-100">
                {s.text}
              </del>
            ),
          )}
        </p>
      )}
    </>
  );
}
