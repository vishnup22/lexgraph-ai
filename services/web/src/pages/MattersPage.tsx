import { useState, type SubmitEvent } from "react";
import { ErrorText } from "../components/ui";
import { api } from "../lib/api";
import { useAsync } from "../lib/useAsync";

export function MattersPage() {
  const matters = useAsync(api.matters, "matters");
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const create = (event: SubmitEvent) => {
    event.preventDefault();
    api.createMatter(name).then(
      () => {
        setName("");
        matters.reload();
      },
      (e: unknown) => {
        setError(e instanceof Error ? e.message : String(e));
      },
    );
  };
  return (
    <div>
      <h1 className="text-xl font-semibold">Matters</h1>
      <ErrorText error={matters.error ?? error} />
      <ul className="mt-4 divide-y rounded border bg-white">
        {matters.data?.map((m) => (
          <li key={m.matter_id} className="px-4 py-2">
            <a className="underline" href={`#/matters/${m.matter_id}`}>
              {m.name}
            </a>
          </li>
        ))}
        {matters.data?.length === 0 && (
          <li className="px-4 py-2 text-stone-500">No matters yet.</li>
        )}
      </ul>
      <form onSubmit={create} className="mt-4 flex gap-2">
        <input
          className="flex-1 rounded border px-2 py-1"
          placeholder="New matter name"
          value={name}
          onChange={(e) => {
            setName(e.target.value);
          }}
          required
          maxLength={300}
        />
        <button className="rounded bg-stone-800 px-3 py-1 text-white" type="submit">
          Create matter
        </button>
      </form>
    </div>
  );
}
