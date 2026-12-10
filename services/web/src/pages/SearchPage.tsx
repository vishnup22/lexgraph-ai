import { useState, type SubmitEvent } from "react";
import { ErrorText } from "../components/ui";
import { api } from "../lib/api";
import type { SearchResult } from "../lib/types";

export function SearchPage() {
  const [text, setText] = useState("");
  const [result, setResult] = useState<SearchResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    setError(null);
    api.search(text).then(setResult, (e: unknown) => {
      setError(e instanceof Error ? e.message : String(e));
    });
  };
  const failures = Object.entries(result?.trace.failures ?? {});
  return (
    <div>
      <form onSubmit={submit} className="flex gap-2">
        <input
          aria-label="Search the corpus"
          className="flex-1 rounded border px-2 py-1"
          minLength={2}
          maxLength={1000}
          required
          value={text}
          onChange={(e) => {
            setText(e.target.value);
          }}
        />
        <button className="rounded bg-stone-800 px-3 py-1 text-white" type="submit">
          Search
        </button>
      </form>
      <ErrorText error={error} />
      {result && (
        <p className="mt-2 text-xs text-stone-600">
          Snapshot {result.snapshot_id} · methods {result.trace.methods_requested.join(", ")}
          {result.trace.stale_hits_dropped > 0 &&
            ` · ${result.trace.stale_hits_dropped} stale index hits dropped`}
        </p>
      )}
      {failures.length > 0 && (
        <p role="alert" className="mt-2 rounded bg-red-50 p-2 text-sm text-red-800">
          Degraded retrieval — results are incomplete:{" "}
          {failures.map(([m, e]) => `${m}: ${e}`).join("; ")}
        </p>
      )}
      <ol className="mt-4 space-y-3">
        {result?.hits.map((hit) => (
          <li key={hit.paragraph_id} className="rounded border bg-white p-3">
            <a
              className="font-medium underline"
              href={`#/reader/${encodeURIComponent(hit.version_id)}?p=${encodeURIComponent(hit.paragraph_id)}`}
            >
              {hit.title}
            </a>
            <span className="ml-2 text-xs text-stone-500">{hit.decision_date ?? "undated"}</span>
            <p className="mt-1 text-sm">{hit.text}</p>
            <p className="mt-1 text-xs text-stone-500">
              {Object.entries(hit.methods)
                .map(([m, r]) => `${m} #${r}`)
                .join(" · ")}
            </p>
          </li>
        ))}
        {result?.hits.length === 0 && (
          <li className="text-sm text-stone-600">No passages found in this snapshot.</li>
        )}
      </ol>
    </div>
  );
}
