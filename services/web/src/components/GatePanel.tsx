import { useState } from "react";
import { api } from "../lib/api";
import type { Actor, Gate } from "../lib/types";
import { ErrorText } from "./ui";

/**
 * Attorney decision on a gated output. The decision names the exact output hash shown, so a
 * changed output can never be approved by a stale screen. The server enforces role, matter
 * membership and hash; this panel only reflects them.
 */
export function GatePanel({
  gate,
  actor,
  onDecided,
}: {
  gate: Gate;
  actor: Actor;
  onDecided: () => void;
}) {
  const [rationale, setRationale] = useState("");
  const [error, setError] = useState<string | null>(null);
  const canApprove = actor.permissions.includes("approve_output");
  const decide = (approve: boolean) => {
    setError(null);
    api
      .decide(gate.gate_id, approve, gate.subject_sha256, rationale)
      .then(onDecided, (e: unknown) => {
        setError(e instanceof Error ? e.message : String(e));
      });
  };
  return (
    <div className="rounded border-2 border-amber-400 bg-white p-4">
      <h2 className="font-semibold">
        Attorney review required ({gate.gate_type.replaceAll("_", " ")})
      </h2>
      <p className="mt-1 font-mono text-xs break-all">Output SHA-256: {gate.subject_sha256}</p>
      {canApprove ? (
        <>
          <textarea
            aria-label="Decision rationale"
            className="mt-2 w-full rounded border p-2 text-sm"
            rows={3}
            placeholder="Rationale (required)"
            value={rationale}
            maxLength={10000}
            onChange={(e) => {
              setRationale(e.target.value);
            }}
          />
          <ErrorText error={error} />
          <div className="mt-2 flex gap-2">
            <button
              className="rounded bg-green-800 px-3 py-1 text-white disabled:opacity-50"
              disabled={!rationale.trim()}
              onClick={() => {
                decide(true);
              }}
            >
              Approve
            </button>
            <button
              className="rounded bg-red-800 px-3 py-1 text-white disabled:opacity-50"
              disabled={!rationale.trim()}
              onClick={() => {
                decide(false);
              }}
            >
              Reject
            </button>
          </div>
        </>
      ) : (
        <p className="mt-2 text-sm text-stone-600">
          Only an attorney on this matter can decide this gate.
        </p>
      )}
    </div>
  );
}
