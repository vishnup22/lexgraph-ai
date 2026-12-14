import { useEffect } from "react";
import {
  ParagraphSummaryAside,
  SummaryBanner,
  summaryLabel,
  summaryUsable,
} from "../components/SummaryColumn";
import { ErrorText } from "../components/ui";
import { api } from "../lib/api";
import { segment } from "../lib/evidence";
import type { Paragraph, StoredSummary } from "../lib/types";
import { useAsync } from "../lib/useAsync";

interface Focus {
  paragraphId: string | null;
  start: number | null;
  end: number | null;
}

/** Legal reader: immutable source text with citation spans and the selected evidence span. */
export function ReaderPage({ versionId, params }: { versionId: string; params: URLSearchParams }) {
  const document = useAsync(() => api.document(versionId), `doc:${versionId}`);
  const matterId = params.get("matter") ?? "";
  const summary = useAsync<StoredSummary | null>(
    () => (matterId ? api.summary(matterId, versionId) : Promise.resolve(null)),
    `summary:${matterId}:${versionId}`,
  );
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
      {matterId && <SummaryStatus error={summary.error} summary={summary.data} />}
      <Paragraphs paragraphs={doc.paragraphs} focus={focus} summary={summary.data} />
    </article>
  );
}

function SummaryStatus({
  error,
  summary,
}: {
  error: string | null;
  summary: StoredSummary | null;
}) {
  if (summary) return <SummaryBanner summary={summary} />;
  return error ? (
    <p className="mt-2 text-sm text-stone-600">
      No summary of this document in the matter: {error}
    </p>
  ) : null;
}

/** The original paragraphs; with a summary, each beside the summary made from its text. */
function Paragraphs({
  paragraphs,
  focus,
  summary,
}: {
  paragraphs: Paragraph[];
  focus: Focus;
  summary: StoredSummary | null;
}) {
  const shown = summary && summaryUsable(summary) ? summary : null;
  const byId = new Map(shown?.report.paragraphs.map((s) => [s.paragraph_id, s]));
  return (
    <div className="mt-4 space-y-3">
      {paragraphs.map((p) =>
        shown ? (
          <div key={p.paragraph_id} className="grid gap-4 md:grid-cols-[3fr_2fr]">
            <ParagraphView paragraph={p} focus={focus} />
            <ParagraphSummaryAside
              summary={byId.get(p.paragraph_id)}
              sourceSha256={p.text_sha256}
              label={summaryLabel(shown)}
            />
          </div>
        ) : (
          <ParagraphView key={p.paragraph_id} paragraph={p} focus={focus} />
        ),
      )}
    </div>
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
      <span className="mr-2 font-mono text-xs text-stone-500">¶{paragraph.ordinal}</span>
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
