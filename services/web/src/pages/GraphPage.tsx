import { useState, type SubmitEvent } from "react";
import { EvidenceLink } from "../components/EvidenceLink";
import { ErrorText } from "../components/ui";
import { api } from "../lib/api";
import type { Neighbor } from "../lib/types";

/** Ontology explorer: one node's typed, provenance-carrying relationships. */
export function GraphPage({ initialKey }: { initialKey: string }) {
  const [key, setKey] = useState(initialKey);
  const [direction, setDirection] = useState<"in" | "out">("out");
  const [neighbors, setNeighbors] = useState<Neighbor[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const explore = (nodeKey: string, dir: "in" | "out") => {
    setKey(nodeKey);
    setError(null);
    api.neighbors(nodeKey, dir).then(setNeighbors, (e: unknown) => {
      setError(e instanceof Error ? e.message : String(e));
    });
  };
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    explore(key, direction);
  };
  return (
    <div>
      <form onSubmit={submit} className="flex gap-2">
        <input
          aria-label="Node key"
          className="flex-1 rounded border px-2 py-1 font-mono text-sm"
          placeholder="e.g. far:9.505 or gao:b-900010"
          required
          value={key}
          onChange={(e) => {
            setKey(e.target.value);
          }}
        />
        <select
          aria-label="Direction"
          className="rounded border"
          value={direction}
          onChange={(e) => {
            setDirection(e.target.value as "in" | "out");
          }}
        >
          <option value="out">outgoing</option>
          <option value="in">incoming</option>
        </select>
        <button className="rounded bg-stone-800 px-3 py-1 text-white" type="submit">
          Explore
        </button>
      </form>
      <ErrorText error={error} />
      <p className="mt-2 text-xs text-stone-600">
        Machine-extracted interpretive relationships stay provisional until an attorney reviews
        them.
      </p>
      <table className="mt-4 w-full border bg-white text-sm">
        <thead className="bg-stone-100 text-left">
          <tr>
            <th className="p-2">Relation</th>
            <th className="p-2">Node</th>
            <th className="p-2">Provenance</th>
            <th className="p-2">Evidence</th>
          </tr>
        </thead>
        <tbody>
          {neighbors?.map((n, i) => (
            <tr key={`${n.relation}-${n.key}-${i}`} className="border-t align-top">
              <td className="p-2">
                {n.direction === "out" ? `${n.relation} →` : `← ${n.relation}`}
              </td>
              <td className="p-2">
                <button
                  className="text-left underline"
                  onClick={() => {
                    explore(n.key, direction);
                  }}
                >
                  {n.label}
                </button>
                <div className="font-mono text-xs text-stone-500">
                  {n.type} · {n.key}
                </div>
              </td>
              <td className="p-2 text-xs">
                {n.method} · {n.review_status}
                {n.party && ` · argued by ${n.party}`}
              </td>
              <td className="p-2">
                {n.evidence_ids.map((id) => (
                  <div key={id}>
                    <EvidenceLink id={id} />
                  </div>
                ))}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {neighbors?.length === 0 && (
        <p className="mt-2 text-sm text-stone-600">No relationships in this direction.</p>
      )}
    </div>
  );
}
