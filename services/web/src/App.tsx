import { useEffect, useState } from "react";
import { ApiError, api } from "./lib/api";
import { useRoute } from "./lib/route";
import type { Actor } from "./lib/types";
import { GraphPage } from "./pages/GraphPage";
import { LoginPage } from "./pages/LoginPage";
import { MatterPage } from "./pages/MatterPage";
import { MattersPage } from "./pages/MattersPage";
import { ReaderPage } from "./pages/ReaderPage";
import { RunPage } from "./pages/RunPage";
import { SearchPage } from "./pages/SearchPage";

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

function Shell({ actor, onLogout }: { actor: Actor; onLogout: () => void }) {
  return (
    <div className="min-h-screen">
      <header className="flex items-center gap-6 border-b border-stone-300 bg-white px-6 py-3">
        <span className="font-semibold">LexGraph AI</span>
        <nav className="flex gap-4 text-sm">
          <a href="#/">Matters</a>
          <a href="#/search">Search</a>
          <a href="#/graph">Ontology</a>
        </nav>
        <span className="ml-auto text-sm text-stone-600">
          {actor.email} · {actor.role}
        </span>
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

function Page({ actor }: { actor: Actor }) {
  const { path, params } = useRoute();
  const [section, id] = path;
  if (section === "matters" && id) return <MatterPage matterId={id} />;
  if (section === "runs" && id) return <RunPage runId={id} actor={actor} />;
  if (section === "reader" && id) return <ReaderPage versionId={id} params={params} />;
  if (section === "search") return <SearchPage />;
  if (section === "graph") return <GraphPage initialKey={params.get("key") ?? ""} />;
  return <MattersPage />;
}
