import { useState, type SubmitEvent } from "react";
import { api } from "../lib/api";
import type { RouteDecision } from "../lib/types";
import { useAsync } from "../lib/useAsync";
import { RoutePanel } from "./RoutePanel";
import { RunCard } from "./RunCard";
import { ErrorText } from "./ui";

/** Messages of one conversation, with the real status of every run they started, and the
 * composer. A message is routed deterministically; the attorney confirms or changes the
 * choice before anything runs. */
export function ChatThread({
  matterId,
  conversationId,
}: {
  matterId: string;
  conversationId: string;
}) {
  const thread = useAsync(() => api.messages(conversationId), `messages:${conversationId}`);
  const [text, setText] = useState("");
  const [routed, setRouted] = useState<{ text: string; decision: RouteDecision } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const send = (event: SubmitEvent) => {
    event.preventDefault();
    setError(null);
    const asked = text;
    api.route(asked).then(
      (decision) => {
        setRouted({ text: asked, decision });
      },
      (e: unknown) => {
        setError(e instanceof Error ? e.message : String(e));
      },
    );
  };
  const done = () => {
    setRouted(null);
    setText("");
    thread.reload();
  };
  return (
    <div>
      <ErrorText error={thread.error} />
      {thread.data?.truncated && (
        <p className="text-xs text-stone-600">Earlier messages are not shown.</p>
      )}
      <ol className="space-y-3" aria-label="Conversation">
        {thread.data?.messages.map((m) => (
          <li key={m.message_id} className="rounded border bg-white p-3 text-sm">
            <p className="whitespace-pre-wrap">{m.text}</p>
            <p className="mt-1 text-xs text-stone-500">{new Date(m.created_at).toLocaleString()}</p>
            {m.run_id && <RunCard runId={m.run_id} />}
          </li>
        ))}
      </ol>
      {routed ? (
        <RoutePanel
          matterId={matterId}
          conversationId={conversationId}
          text={routed.text}
          decision={routed.decision}
          onDone={done}
          onCancel={() => {
            setRouted(null);
          }}
        />
      ) : (
        <form onSubmit={send} className="mt-4 flex flex-col gap-2">
          <textarea
            aria-label="Message"
            className="rounded border p-2"
            rows={3}
            maxLength={8000}
            required
            placeholder="Ask a research question, or ask to summarize, compare or verify a brief"
            value={text}
            onChange={(e) => {
              setText(e.target.value);
            }}
          />
          <ErrorText error={error} />
          <button className="w-fit rounded bg-stone-800 px-3 py-1 text-white" type="submit">
            Send
          </button>
        </form>
      )}
    </div>
  );
}
