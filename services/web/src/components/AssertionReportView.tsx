import type { AssertionReport } from "../lib/types";
import { AssertionCard } from "./AssertionCard";
import { Section } from "./ui";

/** A single-assertion verification report: the status, why, and the verified evidence. */
export function AssertionReportView({ report }: { report: AssertionReport }) {
  const failures = Object.entries(report.retrieval_failures);
  return (
    <div>
      <p role="note" className="rounded border border-amber-300 bg-amber-50 p-3 text-sm">
        {report.disclaimer}
      </p>
      <h2 className="mt-4 text-lg font-semibold">{report.assertion}</h2>
      <p className="text-sm text-stone-700">{report.coverage_note}</p>
      {failures.length > 0 && (
        <p role="alert" className="mt-2 rounded bg-red-50 p-2 text-sm text-red-800">
          Retrieval was degraded: {failures.map(([m, e]) => `${m}: ${e}`).join("; ")}
        </p>
      )}
      <Section title="Why">
        <ul className="list-disc pl-5 text-sm">
          {report.explanation.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      </Section>
      <Section title="Result">
        <AssertionCard assertion={report.result} index={0} />
      </Section>
    </div>
  );
}
