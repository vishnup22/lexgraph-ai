import { useState, type SubmitEvent } from "react";
import { Badge, ErrorText, Section } from "../components/ui";
import { api } from "../lib/api";
import { useAsync } from "../lib/useAsync";

type Workflow = "research" | "brief_verification";

export function MatterPage({ matterId }: { matterId: string }) {
  const runs = useAsync(() => api.runs(matterId), `runs:${matterId}`);
  return (
    <div>
      <h1 className="text-xl font-semibold">Matter</h1>
      <Section title="Start a workflow">
        <StartRun matterId={matterId} onStarted={runs.reload} />
      </Section>
      <Section title="Runs">
        <ErrorText error={runs.error} />
        <table className="w-full border bg-white text-sm">
          <thead className="bg-stone-100 text-left">
            <tr>
              <th className="p-2">Workflow</th>
              <th className="p-2">Status</th>
              <th className="p-2">Snapshot</th>
              <th className="p-2">Created</th>
            </tr>
          </thead>
          <tbody>
            {runs.data?.map((r) => (
              <tr key={r.run_id} className="border-t">
                <td className="p-2">
                  <a className="underline" href={`#/runs/${r.run_id}`}>
                    {r.workflow_type}
                  </a>
                </td>
                <td className="p-2">
                  <Badge status={r.status} />
                </td>
                <td className="p-2">{r.snapshot_id}</td>
                <td className="p-2">{new Date(r.created_at).toLocaleString()}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Section>
    </div>
  );
}

function StartRun({ matterId, onStarted }: { matterId: string; onStarted: () => void }) {
  const [workflow, setWorkflow] = useState<Workflow>("research");
  const [question, setQuestion] = useState("");
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  // No default: the uploader must declare a classification (the server rejects a missing one).
  const [classification, setClassification] = useState("");
  const [error, setError] = useState<string | null>(null);
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    setError(null);
    const payload =
      workflow === "research"
        ? { question }
        : { title, text, classification: Number(classification) };
    api.startRun(matterId, workflow, payload).then(
      (run) => {
        onStarted();
        window.location.hash = `#/runs/${run.run_id}`;
      },
      (e: unknown) => {
        setError(e instanceof Error ? e.message : String(e));
      },
    );
  };
  return (
    <form onSubmit={submit} className="flex flex-col gap-2 rounded border bg-white p-4">
      <select
        aria-label="Workflow"
        className="w-64 rounded border px-2 py-1"
        value={workflow}
        onChange={(e) => {
          setWorkflow(e.target.value as Workflow);
        }}
      >
        <option value="research">Research question</option>
        <option value="brief_verification">Verify a brief</option>
      </select>
      {workflow === "research" ? (
        <textarea
          aria-label="Research question"
          className="rounded border p-2"
          rows={3}
          minLength={10}
          maxLength={4000}
          required
          value={question}
          onChange={(e) => {
            setQuestion(e.target.value);
          }}
        />
      ) : (
        <>
          <input
            aria-label="Brief title"
            className="rounded border px-2 py-1"
            placeholder="Brief title"
            required
            maxLength={300}
            value={title}
            onChange={(e) => {
              setTitle(e.target.value);
            }}
          />
          <textarea
            aria-label="Brief text"
            className="rounded border p-2 font-mono text-xs"
            rows={8}
            minLength={200}
            maxLength={200000}
            required
            value={text}
            onChange={(e) => {
              setText(e.target.value);
            }}
          />
          <label className="text-sm">
            Classification{" "}
            <select
              aria-label="Classification"
              className="rounded border px-1"
              required
              value={classification}
              onChange={(e) => {
                setClassification(e.target.value);
              }}
            >
              <option value="" disabled>
                Select…
              </option>
              <option value={0}>Public</option>
              <option value={1}>Internal</option>
              <option value={2}>Confidential</option>
              <option value={3}>Privileged</option>
            </select>
          </label>
          <p className="text-xs text-stone-600">
            Export-controlled material must not be uploaded; the server rejects classifications
            above its policy.
          </p>
        </>
      )}
      <ErrorText error={error} />
      <button className="w-fit rounded bg-stone-800 px-3 py-1 text-white" type="submit">
        Start
      </button>
    </form>
  );
}
