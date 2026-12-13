import { api } from "../lib/api";
import { useAsync } from "../lib/useAsync";
import { Badge, ErrorText } from "./ui";

const LABELS: Record<string, string> = {
  research: "Research",
  document_summary: "Document summary",
  brief_verification: "Brief verification",
  assertion_verification: "Assertion verification",
};

/** A run started from chat: its real status, read from the server, and a link to the
 * result. Nothing here is generated in the browser. */
export function RunCard({ runId }: { runId: string }) {
  const detail = useAsync(() => api.run(runId), `run-card:${runId}`);
  const run = detail.data?.run;
  const gate = detail.data?.gates.at(-1);
  return (
    <div className="mt-2 rounded border bg-white p-2 text-sm" data-testid="run-card">
      <ErrorText error={detail.error} />
      {run && (
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{LABELS[run.workflow_type] ?? run.workflow_type}</span>
          <Badge status={run.status} />
          {gate && <span className="text-xs text-stone-600">attorney review: {gate.status}</span>}
          {run.error && <span className="text-xs text-red-700">{run.error}</span>}
          <a className="ml-auto underline" href={`#/runs/${encodeURIComponent(runId)}`}>
            Open result
          </a>
          <button className="text-xs underline" onClick={detail.reload}>
            Refresh
          </button>
        </div>
      )}
    </div>
  );
}
