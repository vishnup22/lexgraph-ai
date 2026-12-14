import { useEffect, useState, type ReactNode } from "react";
import { ApiError, api } from "./lib/api";
import { useRoute } from "./lib/route";
import type { Actor } from "./lib/types";
import { useTheme } from "./lib/theme";
import { AuditPage } from "./pages/AuditPage";
import { ChatPage } from "./pages/ChatPage";
import { ComparePage } from "./pages/ComparePage";
import { GraphPage } from "./pages/GraphPage";
import { HomePage } from "./pages/HomePage";
import { LibraryPage } from "./pages/LibraryPage";
import { LoginPage } from "./pages/LoginPage";
import { MatterPage } from "./pages/MatterPage";
import { MattersPage } from "./pages/MattersPage";
import { ReaderPage } from "./pages/ReaderPage";
import { ReviewsPage } from "./pages/ReviewsPage";
import { RunPage } from "./pages/RunPage";

export function App() {
  const [actor, setActor] = useState<Actor | null | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.me().then(setActor, (e: unknown) => {
      if (e instanceof ApiError && e.status === 401) setActor(null);
      else setError(e instanceof Error ? e.message : String(e));
    });
  }, []);
  if (error) return <p className="p-8 text-red-700">Service unavailable: {error}</p>;
  if (actor === undefined) return <p className="p-8">Loading…</p>;
  if (actor === null) return <LoginPage onLogin={setActor} />;
  return (
    <Shell
      actor={actor}
      onLogout={() => {
        void api.logout().finally(() => {
          setActor(null);
        });
      }}
    />
  );
}

const NAV: [string, string][] = [
  ["#/", "Home"],
  ["#/chat", "Chat"],
  ["#/matters", "Matters"],
  ["#/library", "Library"],
  ["#/reviews", "Reviews"],
];

const AUDIT_LINK: [string, string] = ["#/audit", "Audit"];
// Navigation only: the server authorizes every audit request itself.
const canAudit = (actor: Actor) => actor.permissions.includes("view_audit");

function Shell({ actor, onLogout }: { actor: Actor; onLogout: () => void }) {
  const [theme, toggleTheme] = useTheme();
  return (
    <div className="min-h-screen">
      <header className="flex items-center gap-6 border-b border-stone-300 bg-white px-6 py-3">
        <span className="font-semibold">LexGraph AI</span>
        <nav className="flex gap-4 text-sm" aria-label="Workspace">
          {[...NAV, ...(canAudit(actor) ? [AUDIT_LINK] : [])].map(([href, label]) => (
            <a key={href} href={href}>
              {label}
            </a>
          ))}
        </nav>
        <span className="ml-auto text-sm text-stone-600">
          {actor.email} · {actor.role}
        </span>
        <button className="text-sm underline" onClick={toggleTheme}>
          {theme === "dark" ? "Light mode" : "Dark mode"}
        </button>
        <button className="text-sm underline" onClick={onLogout}>
          Sign out
        </button>
      </header>
      <main className="mx-auto max-w-6xl p-6">
        <Page actor={actor} />
      </main>
    </div>
  );
}

type View = (id: string | undefined, params: URLSearchParams, actor: Actor) => ReactNode;

const VIEWS: Record<string, View> = {
  matters: (id) => (id ? <MatterPage matterId={id} /> : <MattersPage />),
  runs: (id, _params, actor) => (id ? <RunPage runId={id} actor={actor} /> : <ReviewsPage />),
  reader: (id, params) => (id ? <ReaderPage versionId={id} params={params} /> : <LibraryPage />),
  chat: (_id, params) => <ChatPage params={params} />,
  library: () => <LibraryPage />,
  search: () => <LibraryPage />,
  compare: (_id, params) => (
    <ComparePage left={params.get("left") ?? ""} right={params.get("right") ?? ""} />
  ),
  reviews: () => <ReviewsPage />,
  audit: (_id, _params, actor) => (canAudit(actor) ? <AuditPage /> : <HomePage actor={actor} />),
  graph: (_id, params) => <GraphPage initialKey={params.get("key") ?? ""} />,
};

function Page({ actor }: { actor: Actor }) {
  const { path, params } = useRoute();
  const [section = "", id] = path;
  const view = Object.hasOwn(VIEWS, section) ? VIEWS[section] : undefined;
  return view ? view(id, params, actor) : <HomePage actor={actor} />;
}
