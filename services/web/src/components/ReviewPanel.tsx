import { useState } from "react";
import { api } from "../lib/api";
import type {
  Actor,
  ReviewAction,
  ReviewOutcome,
  ReviewRecord,
  ReviewTarget,
  ReviewTargetType,
} from "../lib/types";
import { useAsync } from "../lib/useAsync";
import { ErrorText, Section } from "./ui";

const LABEL: Record<ReviewAction, string> = {
  approve: "Approve",
  reject: "Reject",
  request_revision: "Request revision",
  request_research: "Request more research",
  comment: "Comment",
};

// Report approval and rejection are the gate decision (GatePanel); the server enforces the
// same rules whichever control is used.
const ATTORNEY_ACTIONS: Record<string, ReviewAction[]> = {
  report: ["request_revision", "request_research", "comment"],
  assertion: ["approve", "reject", "request_revision", "request_research", "comment"],
  evidence: ["approve", "reject", "comment"],
};

function actionsFor(target: ReviewTarget | undefined, actor: Actor): ReviewAction[] {
  if (!target) return [];
  if (!actor.permissions.includes("approve_output")) return ["comment"];
  return ATTORNEY_ACTIONS[target.target_type] ?? ["comment"];
}

function describe(type: ReviewTargetType, id: string): string {
  if (type === "assertion") return `Assertion ${String(Number(id.split("/")[1]) + 1)}`;
  return type === "report" ? "Report" : `${type.replace("_", " ")} ${id}`;
}

/**
 * Reviews of one run's report (LEX-008). Every review names the hash of the item shown here;
 * if the report changed meanwhile the server refuses it and the reviewer must look again.
 * The review targets are fetched separately from the report on screen, so the form is only
 * offered while both describe the same report (``shownSha``).
 */
export function ReviewPanel({
  runId,
  matterId,
  version,
  shownSha,
  actor,
  onChanged,
}: {
  runId: string;
  matterId: string;
  version: string;
  shownSha: string | null;
  actor: Actor;
  onChanged: () => void;
}) {
  const key = `reviews:${runId}:${version}`;
  const targets = useAsync(() => api.reviewTargets(runId), key);
  const history = useAsync(() => api.runReviews(runId), key);
  const [selected, setSelected] = useState("report");
  const [comment, setComment] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [outcome, setOutcome] = useState<ReviewOutcome | null>(null);
  const target = targets.data?.find((t) => t.target_id === selected);
  const sync = reportSync(targets.data, shownSha);
  const submit = (action: ReviewAction) => {
    if (!target || pending) return; // a double click must not start two follow-up runs
    setError(null);
    setPending(true);
    const review = {
      matter_id: matterId,
      run_id: runId,
      target_type: target.target_type,
      target_id: target.target_id,
      target_sha256: target.sha256,
      action,
      comment,
    };
    api
      .submitReview(review)
      .then(
        (result) => {
          setOutcome(result);
          setComment("");
          history.reload();
          onChanged();
        },
        (e: unknown) => {
          setError(e instanceof Error ? e.message : String(e));
        },
      )
      .finally(() => {
        setPending(false);
      });
  };
  return (
    <Section title="Reviews">
      <ErrorText error={targets.error ?? history.error} />
      {sync === "changed" && (
        <p role="alert" className="text-sm text-amber-800">
          The report changed since this page loaded. Reload the page before reviewing.
        </p>
      )}
      {targets.data && sync === "same" && (
        <ReviewForm
          targets={targets.data}
          selected={selected}
          onSelect={setSelected}
          comment={comment}
          onComment={setComment}
          actions={actionsFor(target, actor)}
          pending={pending}
          onSubmit={submit}
        />
      )}
      <ErrorText error={error} />
      <FollowUp runId={outcome?.follow_up_run_id ?? null} />
      <ReviewHistory reviews={history.data ?? []} />
    </Section>
  );
}

/** Whether the review targets describe the report on screen ("none": nothing to review). */
function reportSync(
  targets: ReviewTarget[] | null,
  shownSha: string | null,
): "none" | "same" | "changed" {
  const reportSha = targets?.find((t) => t.target_type === "report")?.sha256;
  if (reportSha === undefined) return "none";
  return reportSha === shownSha ? "same" : "changed";
}

function FollowUp({ runId }: { runId: string | null }) {
  if (!runId) return null;
  return (
    <p className="mt-1 text-sm">
      Follow-up research started:{" "}
      <a className="underline" href={`#/runs/${runId}`}>
        open run
      </a>
    </p>
  );
}

function ReviewForm({
  targets,
  selected,
  onSelect,
  comment,
  onComment,
  actions,
  pending,
  onSubmit,
}: {
  targets: ReviewTarget[];
  selected: string;
  onSelect: (id: string) => void;
  comment: string;
  onComment: (text: string) => void;
  actions: ReviewAction[];
  pending: boolean;
  onSubmit: (action: ReviewAction) => void;
}) {
  return (
    <div className="rounded border bg-white p-3">
      <label className="block text-sm">
        Item
        <select
          className="ml-2 max-w-full rounded border p-1 text-sm"
          value={selected}
          onChange={(e) => {
            onSelect(e.target.value);
          }}
        >
          {targets.map((t) => (
            <option key={t.target_id} value={t.target_id}>
              {describe(t.target_type, t.target_id)}
              {t.target_type === "assertion" ? `: ${t.label}` : ""}
            </option>
          ))}
        </select>
      </label>
      <textarea
        aria-label="Review comment"
        className="mt-2 w-full rounded border p-2 text-sm"
        rows={3}
        placeholder="Comment (required)"
        value={comment}
        maxLength={4000}
        onChange={(e) => {
          onComment(e.target.value);
        }}
      />
      <div className="mt-2 flex flex-wrap gap-2">
        {actions.map((action) => (
          <button
            key={action}
            className="rounded border px-3 py-1 text-sm disabled:opacity-50"
            disabled={pending || !comment.trim()}
            onClick={() => {
              onSubmit(action);
            }}
          >
            {LABEL[action]}
          </button>
        ))}
      </div>
    </div>
  );
}

function ReviewHistory({ reviews }: { reviews: ReviewRecord[] }) {
  if (reviews.length === 0) return <p className="mt-2 text-sm text-stone-600">No reviews yet.</p>;
  return (
    <ul className="mt-3 space-y-2 text-sm">
      {reviews.map((r) => (
        <li key={r.review_id} className={r.current ? "" : "text-stone-500"}>
          <span className="font-medium">{LABEL[r.action]}</span> ·{" "}
          {describe(r.target_type, r.target_id)} · {r.reviewer_email} ·{" "}
          {new Date(r.created_at).toLocaleString()}
          {!r.current && (
            <span className="ml-2 rounded bg-stone-200 px-1 text-xs">
              no longer applies: {r.invalidated_reason}
            </span>
          )}
          <p className="whitespace-pre-wrap">{r.comment}</p>
        </li>
      ))}
    </ul>
  );
}
