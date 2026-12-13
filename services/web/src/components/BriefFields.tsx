export interface Brief {
  title: string;
  text: string;
  // No default: the uploader must declare a classification (the server rejects a missing one).
  classification: string;
}

export const EMPTY_BRIEF: Brief = { title: "", text: "", classification: "" };

export function briefPayload(brief: Brief): Record<string, unknown> {
  // Never default: an empty classification would read as 0 (Public).
  if (brief.classification === "") throw new Error("declare the brief's classification");
  return { title: brief.title, text: brief.text, classification: Number(brief.classification) };
}

/** The brief to verify: title, pasted text and its declared classification. */
export function BriefFields({ brief, onChange }: { brief: Brief; onChange: (b: Brief) => void }) {
  return (
    <>
      <input
        aria-label="Brief title"
        className="rounded border px-2 py-1"
        placeholder="Brief title"
        required
        maxLength={300}
        value={brief.title}
        onChange={(e) => {
          onChange({ ...brief, title: e.target.value });
        }}
      />
      <textarea
        aria-label="Brief text"
        className="rounded border p-2 font-mono text-xs"
        rows={8}
        minLength={200}
        maxLength={200000}
        required
        value={brief.text}
        onChange={(e) => {
          onChange({ ...brief, text: e.target.value });
        }}
      />
      <label className="text-sm">
        Classification{" "}
        <select
          aria-label="Classification"
          className="rounded border px-1"
          required
          value={brief.classification}
          onChange={(e) => {
            onChange({ ...brief, classification: e.target.value });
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
        Export-controlled material must not be uploaded; the server rejects classifications above
        its policy.
      </p>
    </>
  );
}
