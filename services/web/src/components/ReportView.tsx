import type { ContraryFinding, ContraryRecheck, IssueState, Report } from "../lib/types";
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

function Issues({ issues, passes }: { issues: IssueState[] | undefined; passes?: number }) {
  if (!issues?.length) return null;
  return (
    <Section title={`Issues researched (${passes ?? 1} passes)`}>
      <ul className="space-y-2 text-sm">
        {issues.map((issue) => (
          <li key={issue.index} className="rounded border bg-white p-3">
            <p>
              {issue.index + 1}. {issue.issue}
            </p>
            <p className="text-xs text-stone-600">
              {issue.sufficient ? "Evidence coverage met" : "Evidence coverage NOT met"}:{" "}
              {issue.reason}. Coverage counts passages and documents; it is not a judgment of legal
              adequacy.
            </p>
          </li>
        ))}
      </ul>
    </Section>
  );
}

function Flags({ flags }: { flags: string[] | undefined }) {
  if (!flags?.length) return null;
  return (
    <ul role="alert" className="mt-2 list-disc rounded bg-amber-50 p-2 pl-6 text-sm">
      {flags.map((flag) => (
        <li key={flag}>{flag}</li>
      ))}
    </ul>
  );
}

function Contrary({ candidates }: { candidates: ContraryFinding[] | undefined }) {
  if (!candidates?.length) return null;
  return (
    <Section title="Possible contrary authority (retrieved, not verified as adverse)">
      <ul className="space-y-1 text-sm">
        {candidates.map((c) => (
          <li key={c.paragraph_id}>
            Issue {c.issue + 1}: {c.title} <EvidenceLink id={c.paragraph_id} />
          </li>
        ))}
      </ul>
    </Section>
  );
}

function Recheck({ recheck }: { recheck: ContraryRecheck | null | undefined }) {
  if (!recheck || recheck.skipped_reason) return null;
  return (
    <Section title="Recheck against possible contrary authority">
      <ul className="space-y-1 text-sm">
        {recheck.checks.map((c) => (
          <li key={c.assertion}>
            Assertion {c.assertion + 1}: {c.status.replaceAll("_", " ")}
            {c.verifier_quotes
              .filter((q) => q.passed)
              .map((q, i) => (
                <span key={i}>
                  {" "}
                  <EvidenceLink id={q.evidence_id} />
                </span>
              ))}
          </li>
        ))}
      </ul>
      <p className="mt-1 text-xs text-stone-600">
        A recheck never changes an assertion's own status; it shows where retrieved contrary
        candidates may cut against it.
      </p>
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
      <Flags flags={report.quality_flags} />
      <Issues issues={report.issues} passes={report.passes} />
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
      <Contrary candidates={report.contrary_candidates} />
      <Recheck recheck={report.contrary_recheck} />
      <List title="Planned issues not researched" items={report.not_researched} />
      <List
        title="Unsupported concerns raised (no verified evidence)"
        items={report.unsupported_concerns}
      />
      <List
        title="Evidence omitted for size (not reviewed by models)"
        items={report.omitted_evidence}
      />
      <List
        title="Evidence found but beyond the review limit (not reviewed by models)"
        items={report.evidence_beyond_limit}
      />
    </div>
  );
}
