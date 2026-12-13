import { useState, type SubmitEvent } from "react";
import { ChatThread } from "../components/ChatThread";
import { ErrorText } from "../components/ui";
import { api } from "../lib/api";
import type { Conversation } from "../lib/types";
import { useAsync } from "../lib/useAsync";

function go(matter: string, conversation?: string) {
  const c = conversation ? `&c=${encodeURIComponent(conversation)}` : "";
  window.location.hash = `#/chat?matter=${encodeURIComponent(matter)}${c}`;
}

/** The attorney's chat: one matter, its conversations, and the open conversation. */
export function ChatPage({ params }: { params: URLSearchParams }) {
  const matterId = params.get("matter") ?? "";
  const conversationId = params.get("c") ?? "";
  const matters = useAsync(api.matters, "matters");
  const conversations = useAsync(
    () => (matterId ? api.conversations(matterId) : Promise.resolve([])),
    `conversations:${matterId}`,
  );
  // The matter runs are started in comes from the conversation itself, never the URL alone.
  const conversation = conversations.data?.find((c) => c.conversation_id === conversationId);
  return (
    <div className="grid gap-4 md:grid-cols-[16rem_1fr]">
      <aside className="space-y-3">
        <select
          aria-label="Matter"
          className="w-full rounded border px-2 py-1"
          value={matterId}
          onChange={(e) => {
            go(e.target.value);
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
        <ErrorText error={matters.error} />
        {matterId && (
          <Conversations
            matterId={matterId}
            current={conversationId}
            list={conversations.data}
            listError={conversations.error}
          />
        )}
      </aside>
      <section>
        {conversation ? (
          <ChatThread
            key={conversation.conversation_id}
            matterId={conversation.matter_id}
            conversationId={conversation.conversation_id}
          />
        ) : conversationId && conversations.data ? (
          <p role="alert" className="text-sm text-red-700">
            This conversation is not in the chosen matter.
          </p>
        ) : (
          <p className="text-sm text-stone-600">
            Choose a matter and a conversation, or start a new one.
          </p>
        )}
      </section>
    </div>
  );
}

function Conversations({
  matterId,
  current,
  list,
  listError,
}: {
  matterId: string;
  current: string;
  list: Conversation[] | null;
  listError: string | null;
}) {
  const [title, setTitle] = useState("");
  const [error, setError] = useState<string | null>(null);
  const create = (event: SubmitEvent) => {
    event.preventDefault();
    api.createConversation(matterId, title).then(
      (c) => {
        setTitle("");
        go(matterId, c.conversation_id);
      },
      (e: unknown) => {
        setError(e instanceof Error ? e.message : String(e));
      },
    );
  };
  return (
    <div className="text-sm">
      <form onSubmit={create} className="flex gap-1">
        <input
          aria-label="New conversation title"
          className="min-w-0 flex-1 rounded border px-2 py-1"
          placeholder="New conversation"
          required
          maxLength={200}
          value={title}
          onChange={(e) => {
            setTitle(e.target.value);
          }}
        />
        <button className="rounded border px-2" type="submit">
          Start
        </button>
      </form>
      <ErrorText error={error ?? listError} />
      <ul className="mt-2 space-y-1">
        {list?.map((c) => (
          <li key={c.conversation_id}>
            <a
              className={c.conversation_id === current ? "font-semibold" : "underline"}
              href={`#/chat?matter=${encodeURIComponent(matterId)}&c=${encodeURIComponent(c.conversation_id)}`}
            >
              {c.title}
            </a>
          </li>
        ))}
      </ul>
    </div>
  );
}
