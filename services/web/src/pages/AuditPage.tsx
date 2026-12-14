import { useState } from "react";
import { ErrorText, Section } from "../components/ui";
import { AUDIT_PAGE_SIZE, api } from "../lib/api";
import type { AuditEntry, LimitedDenials } from "../lib/types";
import { useAsync } from "../lib/useAsync";

const FILTERS: [string, string][] = [
  ["", "All actions"],
  ["security.denied", "Refused requests"],
  ["session.login_failed", "Failed sign-ins"],
  ["workflow.start", "Runs started"],
];

/** The tenant's audit log, newest first. The server requires the view_audit permission. */
export function AuditPage() {
  const [action, setAction] = useState("");
  // The id each page starts before; the last one is the page shown.
  const [pages, setPages] = useState<(number | null)[]>([null]);
  const before = pages.at(-1) ?? null;
  const entries = useAsync(() => api.audit(action, before), `audit:${action}:${String(before)}`);
  const limited = useAsync(api.limitedDenials, "limited-denials");
  const next = nextPage(entries.data ?? []);
  return (
    <div>
      <h1 className="text-xl font-semibold">Audit log</h1>
      <ErrorText error={limited.error} />
      <LimitedNotice windows={limited.data ?? []} />
      <Section title="Records">
        <select
          aria-label="Action"
          className="mb-2 rounded border px-2 py-1 text-sm"
          value={action}
          onChange={(e) => {
            setAction(e.target.value);
            setPages([null]);
          }}
        >
          {FILTERS.map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
        <ErrorText error={entries.error} />
        {entries.data && <AuditTable entries={entries.data} />}
        <div className="mt-2 flex gap-4 text-sm">
          {pages.length > 1 && (
            <button
              className="underline"
              onClick={() => {
                setPages(pages.slice(0, -1));
              }}
            >
              Newer
            </button>
          )}
          {next !== null && (
            <button
              className="underline"
              onClick={() => {
                setPages([...pages, next]);
              }}
            >
              Older
            </button>
          )}
        </div>
      </Section>
    </div>
  );
}

/** A full page may have older records after it. */
function nextPage(entries: AuditEntry[]): number | null {
  return entries.length === AUDIT_PAGE_SIZE ? (entries.at(-1)?.audit_id ?? null) : null;
}

function LimitedNotice({ windows }: { windows: LimitedDenials[] }) {
  if (windows.length === 0) return null;
  return (
    <Section title="Refusals counted, not listed one by one">
      <p className="text-sm text-stone-600">
        Above a fixed number per user and minute, refused requests are only counted.
      </p>
      <ul className="text-sm">
        {windows.map((w) => (
          <li key={`${w.actor_id ?? ""}${w.window_start}`}>
            {new Date(w.window_start).toLocaleString()}: {w.denials} refusals, {w.not_itemized} of
            them not listed below (user {w.actor_id ?? "unknown"})
          </li>
        ))}
      </ul>
    </Section>
  );
}

function AuditTable({ entries }: { entries: AuditEntry[] }) {
  if (entries.length === 0) return <p className="text-sm text-stone-600">No records.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-xs">
        <thead>
          <tr>
            {["Time", "Action", "Target", "User", "Detail", "Request id"].map((h) => (
              <th key={h} className="border-b p-1">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {entries.map((e) => (
            <tr key={e.audit_id} className="align-top" data-testid="audit-entry">
              <td className="p-1 whitespace-nowrap">{new Date(e.created_at).toLocaleString()}</td>
              <td className="p-1">{e.action}</td>
              <td className="p-1 break-all">{e.target}</td>
              <td className="p-1 break-all">{e.actor_id ?? "not signed in"}</td>
              <td className="p-1 break-all">{JSON.stringify(e.detail)}</td>
              <td className="p-1 break-all">{e.correlation_id}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
