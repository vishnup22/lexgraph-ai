import { ErrorText, Section } from "../components/ui";
import { api } from "../lib/api";
import { useAsync } from "../lib/useAsync";

/** Results waiting for an attorney's decision, in the matters the user belongs to. */
export function ReviewsPage() {
  const inbox = useAsync(api.inbox, "inbox");
  return (
    <div>
      <h1 className="text-xl font-semibold">Reviews</h1>
      <Section title="Waiting for attorney review">
        <ErrorText error={inbox.error} />
        {inbox.data?.items.length === 0 && (
          <p className="text-sm text-stone-600">Nothing is waiting for review.</p>
        )}
        {inbox.data?.truncated && (
          <p role="alert" className="text-sm text-amber-900">
            More results are waiting than are listed here (oldest first).
          </p>
        )}
        <ul className="space-y-2">
          {inbox.data?.items.map((item) => (
            <li key={item.gate_id} className="rounded border bg-white p-3 text-sm">
              <a className="font-medium underline" href={`#/runs/${item.run_id}`}>
                {item.workflow_type.replace("_", " ")}
              </a>{" "}
              in{" "}
              <a className="underline" href={`#/matters/${item.matter_id}`}>
                {item.matter_name}
              </a>
              <span className="ml-2 text-xs text-stone-500">
                waiting since {new Date(item.waiting_since).toLocaleString()}
              </span>
            </li>
          ))}
        </ul>
      </Section>
    </div>
  );
}
