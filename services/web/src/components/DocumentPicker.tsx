import { useState, type SubmitEvent } from "react";
import { api } from "../lib/api";
import type { SearchHit } from "../lib/types";
import { ErrorText } from "./ui";

export interface PickedDocument {
  versionId: string;
  title: string;
}

function distinct(hits: SearchHit[]): PickedDocument[] {
  const seen = new Map<string, PickedDocument>();
  for (const hit of hits) {
    if (!seen.has(hit.version_id)) {
      seen.set(hit.version_id, { versionId: hit.version_id, title: hit.title });
    }
  }
  return [...seen.values()];
}

/** Find a corpus document by searching the active snapshot, and pick one version. */
export function DocumentPicker({
  label,
  picked,
  onPick,
}: {
  label: string;
  picked: PickedDocument | null;
  onPick: (doc: PickedDocument) => void;
}) {
  const [text, setText] = useState("");
  const [found, setFound] = useState<PickedDocument[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const search = (event: SubmitEvent) => {
    event.preventDefault();
    event.stopPropagation();
    setError(null);
    api.search(text).then(
      (result) => {
        setFound(distinct(result.hits));
      },
      (e: unknown) => {
        setError(e instanceof Error ? e.message : String(e));
      },
    );
  };
  return (
    <div className="rounded border p-2 text-sm">
      <p className="font-medium">
        {label}: {picked ? picked.title : <span className="text-stone-600">none chosen</span>}
      </p>
      <form onSubmit={search} className="mt-1 flex gap-2">
        <input
          aria-label={`${label} search`}
          className="flex-1 rounded border px-2 py-1"
          minLength={2}
          maxLength={1000}
          required
          placeholder="Search the library"
          value={text}
          onChange={(e) => {
            setText(e.target.value);
          }}
        />
        <button className="rounded border px-2" type="submit">
          Find
        </button>
      </form>
      <ErrorText error={error} />
      {found?.length === 0 && <p className="text-stone-600">No documents found.</p>}
      <ul className="mt-1">
        {found?.map((doc) => (
          <li key={doc.versionId}>
            <button
              className="underline"
              type="button"
              onClick={() => {
                onPick(doc);
              }}
            >
              {doc.title}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
