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

function paragraphHref(versionId: string, paragraphId: string): string {
  return readerHref({ versionId, paragraphId, start: null, end: null });
}

/**
 * A document summary (LEX-009). Everything here is AI-generated derived text, labelled as
 * such; every item links to the original paragraphs it cites, which the reader shows
 * unchanged. Partial results and rejected output are stated, never hidden.
 */
export function SummaryReportView({ report }: { report: SummaryReport }) {
  return (
    <div>
      <p role="note" className="rounded bg-amber-100 p-2 text-sm font-medium">
        {report.label}. {report.disclaimer}
      </p>
      <h2 className="mt-3 text-lg font-semibold">{report.title}</h2>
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
      <Coverage report={report} />
      {report.document.skipped_reason === null &&
        SECTION_TITLES.map(([key, title]) => (
          <Items
            key={key}
            title={title}
            items={report.document.sections[key] ?? []}
            versionId={report.version_id}
          />
        ))}
      <Section title={`Paragraph summaries (${String(report.paragraphs.length)})`}>
        <ol className="space-y-3">
          {report.paragraphs.map((p) => (
            <li key={p.paragraph_id} data-testid="paragraph-summary">
              <a
                className="text-xs underline"
                href={paragraphHref(report.version_id, p.paragraph_id)}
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
}: {
  title: string;
  items: SummaryItem[];
  versionId: string;
}) {
  if (items.length === 0) return null;
  return (
    <Section title={title}>
      <ul className="space-y-1 text-sm">
        {items.map((item, index) => (
          <li key={index}>
            {item.text}{" "}
            {item.paragraph_ids.map((id) => (
              <a key={id} className="ml-1 text-xs underline" href={paragraphHref(versionId, id)}>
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
function Coverage({ report }: { report: SummaryReport }) {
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
                <a className="underline" href={paragraphHref(report.version_id, m.paragraph_id)}>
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
