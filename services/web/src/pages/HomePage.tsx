import { useState, type SubmitEvent } from "react";
import { ErrorText, Section } from "../components/ui";
import { api } from "../lib/api";
import type { Actor } from "../lib/types";
import { useAsync } from "../lib/useAsync";

/** Start here: ask in chat, see what waits for review, and open a recent matter. */
export function HomePage({ actor }: { actor: Actor }) {
  const matters = useAsync(api.matters, "matters");
  const inbox = useAsync(api.inbox, "inbox");
  const [matterId, setMatterId] = useState("");
  const start = (event: SubmitEvent) => {
    event.preventDefault();
    window.location.hash = `#/chat?matter=${encodeURIComponent(matterId)}`;
  };
  return (
    <div>
      <h1 className="text-xl font-semibold">Welcome, {actor.email}</h1>
      <Section title="Ask in a matter">
        <form onSubmit={start} className="flex gap-2">
          <select
            aria-label="Matter for chat"
            className="rounded border px-2 py-1"
            required
            value={matterId}
            onChange={(e) => {
              setMatterId(e.target.value);
            }}
          >
            <option value="" disabled>
              Choose a matter…
            </option>
            {matters.data?.map((m) => (
              <option key={m.matter_id} value={m.matter_id}>
                {m.name}
              </option>
            ))}
          </select>
          <button className="rounded bg-stone-800 px-3 py-1 text-white" type="submit">
            Open chat
          </button>
        </form>
        <ErrorText error={matters.error} />
      </Section>
      <Section title="Waiting for review">
        <ErrorText error={inbox.error} />
        {inbox.data && (
          <p className="text-sm">
            <a className="underline" href="#/reviews">
              {inbox.data.truncated ? "More than " : ""}
              {inbox.data.items.length} result{inbox.data.items.length === 1 ? "" : "s"} waiting for
              attorney review
            </a>
          </p>
        )}
      </Section>
      <Section title="Recent matters">
        <ul className="space-y-1 text-sm">
          {matters.data?.slice(0, 5).map((m) => (
            <li key={m.matter_id}>
              <a className="underline" href={`#/matters/${m.matter_id}`}>
                {m.name}
              </a>
            </li>
          ))}
        </ul>
        {matters.data?.length === 0 && (
          <p className="text-sm text-stone-600">
            No matters yet.{" "}
            <a className="underline" href="#/matters">
              Create one
            </a>
            .
          </p>
        )}
      </Section>
    </div>
  );
}
