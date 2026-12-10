import { useEffect } from "react";
import { ErrorText } from "../components/ui";
import { api } from "../lib/api";
import { segment } from "../lib/evidence";
import type { Paragraph } from "../lib/types";
import { useAsync } from "../lib/useAsync";

interface Focus {
  paragraphId: string | null;
  start: number | null;
  end: number | null;
}

/** Legal reader: immutable source text with citation spans and the selected evidence span. */
export function ReaderPage({ versionId, params }: { versionId: string; params: URLSearchParams }) {
  const document = useAsync(() => api.document(versionId), `doc:${versionId}`);
  const focus: Focus = {
    paragraphId: params.get("p"),
    start: params.has("start") ? Number(params.get("start")) : null,
    end: params.has("end") ? Number(params.get("end")) : null,
  };
  useEffect(() => {
    if (document.data && focus.paragraphId) {
      window.document.getElementById(focus.paragraphId)?.scrollIntoView({ block: "center" });
    }
  }, [document.data, focus.paragraphId]);
  const doc = document.data;
  if (!doc) return <ErrorText error={document.error} />;
  return (
    <article>
      {doc.is_synthetic && (
        <p role="note" className="mb-3 rounded bg-purple-100 p-2 text-sm">
          SYNTHETIC document — not legal authority.
        </p>
      )}
      <h1 className="text-xl font-semibold">{doc.title}</h1>
      <p className="text-sm text-stone-600">
        {doc.tribunal} · {doc.document_type} · {doc.decision_date ?? "undated"} ·{" "}
        {doc.docket_numbers.join(", ")}
      </p>
      <p className="text-xs text-stone-500">
        Source {doc.source_system}{" "}
        {doc.source_url && (
          <a className="underline" href={doc.source_url}>
            {doc.source_url}
          </a>
        )}{" "}
        · acquired {new Date(doc.acquired_at).toLocaleDateString()} · licence {doc.license} ·
        version {doc.version_id}
      </p>
      <div className="mt-4 space-y-3">
        {doc.paragraphs.map((p) => (
          <ParagraphView key={p.paragraph_id} paragraph={p} focus={focus} />
        ))}
      </div>
    </article>
  );
}

function ParagraphView({ paragraph, focus }: { paragraph: Paragraph; focus: Focus }) {
  const focused = paragraph.paragraph_id === focus.paragraphId;
  const spans = paragraph.citations.map((c) => ({
    start: c.start,
    end: c.end,
    kind: "citation" as const,
    title: `${c.kind}${c.key ? ` · ${c.key}` : ""}${c.warnings.length ? ` · ${c.warnings.join("; ")}` : ""}`,
  }));
  const evidence =
    focused && focus.start !== null && focus.end !== null
      ? [{ start: focus.start, end: focus.end, kind: "evidence" as const, title: "cited evidence" }]
      : [];
  return (
    <p
      id={paragraph.paragraph_id}
      className={`rounded p-2 text-sm leading-relaxed ${focused ? "bg-amber-50 ring-2 ring-amber-400" : ""} ${paragraph.footnote_number !== null ? "text-xs text-stone-700" : ""}`}
    >
      <span className="mr-2 font-mono text-xs text-stone-400">¶{paragraph.ordinal}</span>
      {segment(paragraph.text, [...evidence, ...spans]).map((s, i) =>
        s.kind === "plain" ? (
          <span key={i}>{s.text}</span>
        ) : (
          <mark
            key={i}
            title={s.title}
            className={s.kind === "evidence" ? "bg-amber-300" : "bg-sky-100"}
          >
            {s.text}
          </mark>
        ),
      )}
    </p>
  );
}
