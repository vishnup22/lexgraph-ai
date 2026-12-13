import { useEffect, useState } from "react";
import { GatePanel } from "../components/GatePanel";
import { AssertionReportView } from "../components/AssertionReportView";
import { ReportView } from "../components/ReportView";
import { ReviewPanel } from "../components/ReviewPanel";
import { SummaryReportView } from "../components/SummaryReportView";
import { Badge, ErrorText, Section } from "../components/ui";
import { api } from "../lib/api";
import type { Actor, AssertionReport, Report, RunDetail, Step, SummaryReport } from "../lib/types";
import { useAsync } from "../lib/useAsync";

const ACTIVE = new Set(["pending", "running"]);
const POLL_MS = 3000;

export function RunPage({ runId, actor }: { runId: string; actor: Actor }) {
  const detail = useAsync(() => api.run(runId), `run:${runId}`);
  const [error, setError] = useState<string | null>(null);
  const status = detail.data?.run.status;
  const { reload } = detail;
  useEffect(() => {
    if (!status || !ACTIVE.has(status)) return;
    const timer = window.setTimeout(reload, POLL_MS);
    return () => {
      window.clearTimeout(timer);
    };
  }, [status, reload, detail.data]);
  const act = (action: Promise<unknown>) => {
    setError(null);
    action.then(reload, (e: unknown) => {
      setError(e instanceof Error ? e.message : String(e));
    });
  };
  if (!detail.data) return <ErrorText error={detail.error} />;
  return <RunView detail={detail.data} actor={actor} error={error} act={act} reload={reload} />;
}

interface RunViewProps {
  detail: RunDetail;
  actor: Actor;
  error: string | null;
  act: (action: Promise<unknown>) => void;
  reload: () => void;
}

function RunView({ detail, actor, error, act, reload }: RunViewProps) {
  const { run, steps, gates } = detail;
  const report = steps.find((s) => s.step_name === "report");
  const pending = gates.find((g) => g.status === "pending");
  const finished = ["completed", "rejected", "failed", "cancelled"].includes(run.status);
  return (
    <div>
      <a className="text-sm underline" href={`#/matters/${run.matter_id}`}>
        ← Matter
      </a>
      <h1 className="mt-2 flex items-center gap-3 text-xl font-semibold">
        {run.workflow_type.replaceAll("_", " ")} <Badge status={run.status} />
      </h1>
      <p className="text-sm text-stone-600">
        Corpus snapshot {run.snapshot_id} · budget{" "}
        {Object.entries(run.budget)
          .map(([k, v]) => `${k} ${v}`)
          .join(", ")}
      </p>
      {run.error && (
        <p role="alert" className="mt-2 text-sm text-red-800">
          Error: {run.error}
        </p>
      )}
      <ErrorText error={error} />
      {!finished && (
        <button
          className="mt-2 rounded border px-3 py-1 text-sm"
          onClick={() => {
            act(api.cancel(run.run_id));
          }}
        >
          Cancel run
        </button>
      )}
      {pending && (
        <div className="mt-4">
          <GatePanel gate={pending} actor={actor} onDecided={reload} />
        </div>
      )}
      {report && (
        <div className="mt-4">
          <ReportFor
            workflowType={run.workflow_type}
            output={report.output}
            matterId={run.matter_id}
          />
        </div>
      )}
      <ReviewPanel
        runId={run.run_id}
        matterId={run.matter_id}
        version={`${report?.output_sha256 ?? "none"}:${gates.map((g) => g.status).join(",")}`}
        shownSha={report?.output_sha256 ?? null}
        actor={actor}
        onChanged={reload}
      />
      <Section title="Steps (audit trail)">
        <ol className="space-y-2">
          {steps.map((step) => (
            <StepItem
              key={step.step_index}
              step={step}
              canRewind={run.status !== "running"}
              onRewind={() => {
                act(api.rewind(run.run_id, step.step_index));
              }}
            />
          ))}
        </ol>
      </Section>
      <Section title="Approval history">
        <ul className="text-sm">
          {gates.map((g) => (
            <li key={g.gate_id}>
              {g.gate_type} · {g.status}
              {g.decided_at && ` · ${new Date(g.decided_at).toLocaleString()}`}
              {g.rationale && ` · “${g.rationale}”`}
            </li>
          ))}
        </ul>
      </Section>
    </div>
  );
}

function StepItem({
  step,
  canRewind,
  onRewind,
}: {
  step: Step;
  canRewind: boolean;
  onRewind: () => void;
}) {
  return (
    <li className="rounded border bg-white p-2 text-sm">
      <details>
        <summary className="cursor-pointer">
          {step.step_index + 1}. {step.step_name} · {new Date(step.completed_at).toLocaleString()}
        </summary>
        <p className="mt-1 font-mono text-xs break-all">output SHA-256 {step.output_sha256}</p>
        <pre className="mt-1 max-h-96 overflow-auto bg-stone-100 p-2 text-xs">
          {JSON.stringify(step.output, null, 2)}
        </pre>
        {canRewind && (
          <button className="mt-1 text-xs underline" onClick={onRewind}>
            Re-run from this step (supersedes later steps and invalidates their approvals)
          </button>
        )}
      </details>
    </li>
  );
}

/** The report view for a workflow type; each report has its own shape. */
function ReportFor({
  workflowType,
  output,
  matterId,
}: {
  workflowType: string;
  output: unknown;
  matterId: string;
}) {
  switch (workflowType) {
    case "assertion_verification":
      return <AssertionReportView report={output as AssertionReport} />;
    case "document_summary":
      return <SummaryReportView report={output as SummaryReport} matterId={matterId} />;
    default:
      return <ReportView report={output as Report} />;
  }
}
