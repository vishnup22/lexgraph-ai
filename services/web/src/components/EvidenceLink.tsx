import { parseEvidenceId, readerHref } from "../lib/evidence";

/** Link to the exact evidence span in the reader; malformed ids are flagged, never repaired. */
export function EvidenceLink({ id }: { id: string }) {
  const ref = parseEvidenceId(id);
  if (!ref)
    return <span className="font-mono text-xs text-red-700">invalid evidence id: {id}</span>;
  return (
    <a className="font-mono text-xs underline" href={readerHref(ref)}>
      {id}
    </a>
  );
}
