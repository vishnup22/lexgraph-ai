import type { ParagraphSummary, StoredSummary } from "../lib/types";

/** The reader's view of a matter's latest summary of this document: the label, the
 * attorney review state, and per paragraph the summary made from exactly this text. */
/** Summaries are shown beside the original only while their report is pending review or
 * approved; a rejected or invalidated report's summaries are withheld. */
export function summaryUsable(summary: StoredSummary): boolean {
  return summary.review_status === "pending" || summary.review_status === "approved";
}

export function summaryLabel(summary: StoredSummary): string {
  return summary.review_status === "approved"
    ? "AI summary, report approved by an attorney"
    : "AI summary, unreviewed";
}

export function SummaryBanner({ summary }: { summary: StoredSummary }) {
  if (!summaryUsable(summary)) {
    return (
      <p role="alert" className="mb-3 rounded bg-red-50 p-2 text-sm" data-testid="summary-banner">
        The matter's latest summary of this document was {summary.review_status} on attorney review;
        its summaries are not shown.{" "}
        <a className="underline" href={`#/runs/${encodeURIComponent(summary.run_id)}`}>
          Open the summary report
        </a>
      </p>
    );
  }
  return (
    <p role="note" className="mb-3 rounded bg-amber-100 p-2 text-sm" data-testid="summary-banner">
      Summaries on the right are {summary.report.label} (attorney review: {summary.review_status}).
      The original text on the left is authoritative.{" "}
      <a className="underline" href={`#/runs/${encodeURIComponent(summary.run_id)}`}>
        Open the summary report
      </a>
    </p>
  );
}

export function ParagraphSummaryAside({
  summary,
  sourceSha256,
  label,
}: {
  summary: ParagraphSummary | undefined;
  sourceSha256: string;
  label: string;
}) {
  if (!summary) return <aside className="text-xs text-stone-500">Not summarized.</aside>;
  if (summary.source_text_sha256 !== sourceSha256) {
    return (
      <aside role="alert" className="text-xs text-red-700">
        The summary was made from different text; it is not shown.
      </aside>
    );
  }
  return (
    <aside className="text-sm" data-testid="aside-summary">
      <p className="text-xs text-stone-500">{label}</p>
      <p>{summary.one_sentence}</p>
      <details>
        <summary className="cursor-pointer text-xs">Short summary</summary>
        <p>{summary.short}</p>
      </details>
    </aside>
  );
}
