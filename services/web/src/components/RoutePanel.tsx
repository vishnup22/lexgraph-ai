import { useState, type SubmitEvent } from "react";
import { api } from "../lib/api";
import type { Intent, RouteDecision } from "../lib/types";
import { BriefFields, EMPTY_BRIEF, briefPayload, type Brief } from "./BriefFields";
import { DocumentPicker, type PickedDocument } from "./DocumentPicker";
import { ErrorText } from "./ui";

const LABEL: Record<Intent, string> = {
  research: "Research question",
  document_summary: "Summarize a document",
  brief_verification: "Verify a brief",
  compare: "Compare two documents",
  unsupported: "Not supported",
  clarify: "Choose",
};

interface Props {
  matterId: string;
  conversationId: string;
  text: string;
  decision: RouteDecision;
  onDone: () => void;
  onCancel: () => void;
}

/** What the message was routed to, with the inputs that workflow needs. The attorney may
 * pick another workflow; nothing starts until they confirm. */
export function RoutePanel(props: Props) {
  const { decision } = props;
  const routed = decision.intent !== "clarify" && decision.intent !== "unsupported";
  const [chosen, setChosen] = useState<Intent | null>(routed ? decision.intent : null);
  return (
    <div className="mt-4 rounded border border-stone-300 bg-white p-3 text-sm" data-testid="route">
      <p className="font-medium">{chosen ? `Routed to: ${LABEL[chosen]}` : decision.reason}</p>
      {routed && <p className="text-xs text-stone-600">{decision.reason}</p>}
      <div className="mt-2 flex flex-wrap gap-2">
        {decision.options
          .filter((o) => o !== chosen)
          .map((option) => (
            <button
              key={option}
              className="rounded border px-2 py-0.5"
              onClick={() => {
                setChosen(option);
              }}
            >
              {chosen ? `Instead: ${LABEL[option]}` : LABEL[option]}
            </button>
          ))}
        <button className="underline" onClick={props.onCancel}>
          {decision.intent === "unsupported" ? "Close" : "Cancel"}
        </button>
      </div>
      {chosen && <Inputs key={chosen} intent={chosen} {...props} />}
    </div>
  );
}

function Inputs({ intent, ...props }: Props & { intent: Intent }) {
  switch (intent) {
    case "research":
      return <Research {...props} />;
    case "document_summary":
      return <Summary {...props} />;
    case "brief_verification":
      return <VerifyBrief {...props} />;
    case "compare":
      return <Compare {...props} />;
    default:
      return null;
  }
}

/** Run ``start`` (which returns the run it started, if any), then record the message.
 * One submission at a time; a run that started but could not be linked to the message is
 * reported with its link, so it is never started twice by a retry. */
function useSubmit(props: Props, start: () => Promise<string | null>) {
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [orphan, setOrphan] = useState<string | null>(null);
  const record = (runId: string | null) =>
    runId === "research"
      ? api.postMessage(props.conversationId, { text: props.text, research: true })
      : api
          .postMessage(props.conversationId, {
            text: props.text,
            ...(runId ? { run_id: runId } : {}),
          })
          .catch((e: unknown) => {
            if (runId) setOrphan(runId);
            throw e;
          });
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    if (pending || orphan) return;
    setError(null);
    setPending(true);
    start()
      .then(record)
      .then(props.onDone, (e: unknown) => {
        setError(e instanceof Error ? e.message : String(e));
      })
      .finally(() => {
        setPending(false);
      });
  };
  return { submit, error, busy: pending || orphan !== null, orphan };
}

function Confirm({
  label,
  state,
  disabled,
}: {
  label: string;
  state: { error: string | null; busy: boolean; orphan: string | null };
  disabled?: boolean;
}) {
  return (
    <>
      <ErrorText error={state.error} />
      {state.orphan && (
        <p role="alert" className="text-sm text-red-700">
          The run was started but could not be recorded in this conversation.{" "}
          <a className="underline" href={`#/runs/${encodeURIComponent(state.orphan)}`}>
            Open the run
          </a>
          ; it is also listed in the matter.
        </p>
      )}
      <button
        className="w-fit rounded bg-stone-800 px-3 py-1 text-white disabled:opacity-50"
        type="submit"
        disabled={(disabled ?? false) || state.busy}
      >
        {label}
      </button>
    </>
  );
}

function Research(props: Props) {
  // The research run is started by the message endpoint, so it sees the conversation.
  const state = useSubmit(props, () => Promise.resolve("research"));
  return (
    <form onSubmit={state.submit} className="mt-2 flex flex-col gap-2">
      <Confirm label="Start research" state={state} />
    </form>
  );
}

function Summary(props: Props) {
  const [doc, setDoc] = useState<PickedDocument | null>(null);
  const state = useSubmit(props, () =>
    doc
      ? api
          .startRun(props.matterId, "document_summary", { version_id: doc.versionId })
          .then((r) => r.run_id)
      : Promise.reject(new Error("choose a document")),
  );
  return (
    <div className="mt-2 flex flex-col gap-2">
      <DocumentPicker label="Document" picked={doc} onPick={setDoc} />
      <form onSubmit={state.submit}>
        <Confirm label="Summarize" state={state} disabled={!doc} />
      </form>
    </div>
  );
}

function VerifyBrief(props: Props) {
  const [brief, setBrief] = useState<Brief>(EMPTY_BRIEF);
  const state = useSubmit(props, () =>
    Promise.resolve()
      .then(() => api.startRun(props.matterId, "brief_verification", briefPayload(brief)))
      .then((r) => r.run_id),
  );
  return (
    <form onSubmit={state.submit} className="mt-2 flex flex-col gap-2">
      <BriefFields brief={brief} onChange={setBrief} />
      <Confirm label="Verify brief" state={state} />
    </form>
  );
}

function Compare(props: Props) {
  const [left, setLeft] = useState<PickedDocument | null>(null);
  const [right, setRight] = useState<PickedDocument | null>(null);
  const open = () => {
    if (left && right) {
      window.location.hash = `#/compare?left=${encodeURIComponent(left.versionId)}&right=${encodeURIComponent(right.versionId)}`;
    }
  };
  // A comparison is computed on demand (no run): the message is recorded, then it opens.
  const state = useSubmit({ ...props, onDone: open }, () => Promise.resolve(null));
  return (
    <div className="mt-2 flex flex-col gap-2">
      <DocumentPicker label="Earlier version" picked={left} onPick={setLeft} />
      <DocumentPicker label="Later version" picked={right} onPick={setRight} />
      <form onSubmit={state.submit}>
        <Confirm label="Compare" state={state} disabled={!left || !right} />
      </form>
    </div>
  );
}
