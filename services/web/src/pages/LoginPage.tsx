import { useState, type SubmitEvent } from "react";
import { api } from "../lib/api";
import type { Actor } from "../lib/types";

export function LoginPage({ onLogin }: { onLogin: (actor: Actor) => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    setError(null);
    api.login(email, password).then(onLogin, (e: unknown) => {
      setError(e instanceof Error ? e.message : String(e));
    });
  };
  return (
    <form
      onSubmit={submit}
      className="mx-auto mt-24 flex max-w-sm flex-col gap-3 rounded border bg-white p-6"
    >
      <h1 className="text-lg font-semibold">Sign in to LexGraph AI</h1>
      <label className="flex flex-col text-sm">
        Email
        <input
          className="rounded border px-2 py-1"
          type="email"
          autoComplete="username"
          value={email}
          onChange={(e) => {
            setEmail(e.target.value);
          }}
          required
        />
      </label>
      <label className="flex flex-col text-sm">
        Password
        <input
          className="rounded border px-2 py-1"
          type="password"
          autoComplete="current-password"
          value={password}
          onChange={(e) => {
            setPassword(e.target.value);
          }}
          required
        />
      </label>
      {error && (
        <p role="alert" className="text-sm text-red-700">
          {error}
        </p>
      )}
      <button className="rounded bg-stone-800 px-3 py-1.5 text-white" type="submit">
        Sign in
      </button>
    </form>
  );
}
