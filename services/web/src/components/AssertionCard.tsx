import type { QuoteResult, VerifiedAssertion } from "../lib/types";
import { EvidenceLink } from "./EvidenceLink";
import { Badge } from "./ui";

function Quotes({ label, quotes }: { label: string; quotes: QuoteResult[] }) {
  if (quotes.length === 0) return null;
  return (
    <div className="mt-2">
      <p className="text-xs font-semibold uppercase text-stone-500">{label}</p>
      <ul className="mt-1 space-y-1">
        {quotes.map((q, i) => (
          <li key={`${q.evidence_id}-${i}`} className="text-sm">
            <span className={q.passed ? "text-green-800" : "text-red-800"}>
              {q.passed ? "✓ quote verified" : "✗ quote failed"} ({q.match})
            </span>{" "}
            “{q.quote}” — <EvidenceLink id={q.evidence_id} />
            {q.reason && <span className="text-xs text-red-800"> · {q.reason}</span>}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function AssertionCard({
  assertion,
  index,
}: {
  assertion: VerifiedAssertion;
  index: number;
}) {
  return (
    <article className="rounded border bg-white p-4" data-testid="assertion">
      <header className="flex items-start gap-2">
        <span className="text-sm text-stone-500">#{index + 1}</span>
        <p className="flex-1">{assertion.text}</p>
        <Badge status={assertion.status} />
      </header>
      <p className="mt-1 text-xs text-stone-500">
        {assertion.kind} ·{" "}
        {assertion.human_validated ? "attorney validated" : "not yet validated by an attorney"}
      </p>
      <Quotes label="Cited support" quotes={assertion.support} />
      {assertion.verifier_verdict && (
        <div className="mt-2 text-sm">
          <span className="font-semibold">Independent verifier:</span> {assertion.verifier_verdict}
          {assertion.verifier_rationale && (
            <span className="text-stone-700"> — {assertion.verifier_rationale}</span>
          )}
        </div>
      )}
      <Quotes label="Verifier quotes" quotes={assertion.verifier_quotes} />
      {assertion.citations.length > 0 && (
        <ul className="mt-2 text-sm">
          {assertion.citations.map((c, i) => (
            <li key={`${c.raw}-${i}`}>
              <span className="font-mono text-xs">{c.raw}</span> — {c.status.replaceAll("_", " ")}
              {c.issues.length > 0 && (
                <span className="text-xs text-red-800"> ({c.issues.join("; ")})</span>
              )}
            </li>
          ))}
        </ul>
      )}
      {assertion.issues.length > 0 && (
        <ul className="mt-2 list-disc pl-5 text-sm text-red-800">
          {assertion.issues.map((issue) => (
            <li key={issue}>{issue}</li>
          ))}
        </ul>
      )}
    </article>
  );
}
