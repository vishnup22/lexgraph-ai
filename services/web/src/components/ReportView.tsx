import type { Report } from "../lib/types";
import { AssertionCard } from "./AssertionCard";
import { EvidenceLink } from "./EvidenceLink";
import { Section } from "./ui";

function List({ title, items }: { title: string; items: string[] | undefined }) {
  if (!items?.length) return null;
  return (
    <Section title={title}>
      <ul className="list-disc pl-5 text-sm">
        {items.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
    </Section>
  );
}

export function ReportView({ report }: { report: Report }) {
  const failures = Object.entries(report.retrieval_failures ?? {});
  return (
    <div>
      <p role="note" className="rounded border border-amber-300 bg-amber-50 p-3 text-sm">
        {report.disclaimer}
      </p>
      <h2 className="mt-4 text-lg font-semibold">{report.question ?? report.title}</h2>
      <p className="text-sm text-stone-700">{report.coverage_note}</p>
      <p className="mt-2 flex flex-wrap gap-3 text-sm">
        {Object.entries(report.status_counts).map(([status, count]) => (
          <span key={status}>
            {status.replaceAll("_", " ")}: <strong>{count}</strong>
          </span>
        ))}
      </p>
      {failures.length > 0 && (
        <p role="alert" className="mt-2 rounded bg-red-50 p-2 text-sm text-red-800">
          Retrieval was degraded: {failures.map(([m, e]) => `${m}: ${e}`).join("; ")}
        </p>
      )}
      <Section title="Assertions">
        <div className="space-y-3">
          {report.assertions.map((a, i) => (
            <AssertionCard key={`${a.text}-${i}`} assertion={a} index={i} />
          ))}
          {report.assertions.length === 0 && (
            <p className="text-sm text-stone-600">No assertions were produced.</p>
          )}
        </div>
      </Section>
      <List title="Unanswered" items={report.unanswered} />
      {report.counterarguments && report.counterarguments.length > 0 && (
        <Section title="Opposing-counsel challenge">
          <ul className="space-y-2 text-sm">
            {report.counterarguments.map((c, i) => (
              <li key={`${c.argument}-${i}`} className="rounded border bg-white p-3">
                <p>{c.argument}</p>
                <p className="text-xs text-stone-600">
                  {c.kind} · {c.supported ? "support verified" : "support NOT verified"}
                </p>
                {c.support.map((q, j) => (
                  <div key={j}>
                    <EvidenceLink id={q.evidence_id} />
                  </div>
                ))}
              </li>
            ))}
          </ul>
        </Section>
      )}
      <List
        title="Unsupported concerns raised (no verified evidence)"
        items={report.unsupported_concerns}
      />
      <List
        title="Evidence omitted for size (not reviewed by models)"
        items={report.omitted_evidence}
      />
    </div>
  );
}
