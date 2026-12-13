import { readerHref } from "../lib/evidence";
import type { SummaryItem, SummaryReport } from "../lib/types";
import { Section } from "./ui";

const SECTION_TITLES: [string, string][] = [
  ["executive_summary", "Executive summary"],
  ["key_facts", "Key facts"],
  ["issues", "Issues"],
  ["arguments", "Arguments"],
  ["holdings", "Holdings"],
  ["outcome", "Outcome"],
];

/** The original paragraph in the reader, with this matter's summaries beside it. */
function paragraphHref(versionId: string, paragraphId: string, matterId: string): string {
  const href = readerHref({ versionId, paragraphId, start: null, end: null });
  return `${href}&matter=${encodeURIComponent(matterId)}`;
}

/**
 * A document summary (LEX-009). Everything here is AI-generated derived text, labelled as
 * such; every item links to the original paragraphs it cites, which the reader shows
 * unchanged. Partial results and rejected output are stated, never hidden.
 */
export function SummaryReportView({
  report,
  matterId,
}: {
  report: SummaryReport;
  matterId: string;
}) {
  return (
    <div>
      <p role="note" className="rounded bg-amber-100 p-2 text-sm font-medium">
        {report.label}. {report.disclaimer}
      </p>
      <h2 className="mt-3 text-lg font-semibold">{report.title}</h2>
      <a
        className="text-sm underline"
        href={`#/reader/${encodeURIComponent(report.version_id)}?matter=${encodeURIComponent(matterId)}`}
      >
        Read the original with these summaries beside each paragraph
      </a>
      {report.partial && (
        <div role="alert" className="mt-2 text-sm text-amber-900">
          Partial summary:
          <ul className="ml-5 list-disc">
            {report.partial_reasons.map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
        </div>
      )}
      <Coverage report={report} matterId={matterId} />
      {report.document.skipped_reason === null &&
        SECTION_TITLES.map(([key, title]) => (
          <Items
            key={key}
            title={title}
            items={report.document.sections[key] ?? []}
            versionId={report.version_id}
            matterId={matterId}
          />
        ))}
      <Section title={`Paragraph summaries (${String(report.paragraphs.length)})`}>
        <ol className="space-y-3">
          {report.paragraphs.map((p) => (
            <li key={p.paragraph_id} data-testid="paragraph-summary">
              <a
                className="text-xs underline"
                href={paragraphHref(report.version_id, p.paragraph_id, matterId)}
              >
                ¶ {p.ordinal} (original)
              </a>
              <p className="font-medium">{p.one_sentence}</p>
              <details>
                <summary className="cursor-pointer text-sm">Short summary</summary>
                <p className="text-sm">{p.short}</p>
              </details>
            </li>
          ))}
        </ol>
      </Section>
    </div>
  );
}

function Items({
  title,
  items,
  versionId,
  matterId,
}: {
  title: string;
  items: SummaryItem[];
  versionId: string;
  matterId: string;
}) {
  if (items.length === 0) return null;
  return (
    <Section title={title}>
      <ul className="space-y-1 text-sm">
        {items.map((item, index) => (
          <li key={index}>
            {item.text}{" "}
            {item.paragraph_ids.map((id) => (
              <a
                key={id}
                className="ml-1 text-xs underline"
                href={paragraphHref(versionId, id, matterId)}
              >
                [¶]
              </a>
            ))}
          </li>
        ))}
      </ul>
    </Section>
  );
}

/** Exactly which paragraphs the summary does not cover, and why. */
function Coverage({ report, matterId }: { report: SummaryReport; matterId: string }) {
  const rejected = report.rejected.length + report.document.rejected_items;
  return (
    <div className="mt-2 text-sm" data-testid="coverage">
      <p>
        {report.paragraphs.length} of {report.paragraphs_total} paragraphs summarized ·{" "}
        {report.read_in_full.length} short paragraphs to read in full ·{" "}
        {report.not_summarized.length} not summarized · {rejected} model outputs rejected
      </p>
      {report.not_summarized.length > 0 && (
        <details>
          <summary className="cursor-pointer">Paragraphs not summarized</summary>
          <ul className="ml-5 list-disc">
            {report.not_summarized.map((m) => (
              <li key={m.paragraph_id}>
                <a
                  className="underline"
                  href={paragraphHref(report.version_id, m.paragraph_id, matterId)}
                >
                  {m.paragraph_id}
                </a>
                : {m.reason}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
