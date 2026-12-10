import type { ReactNode } from "react";
import type { AssertionStatus, RunStatus } from "../lib/types";

const ASSERTION_STYLE: Record<AssertionStatus, string> = {
  supported: "bg-green-100 text-green-900",
  partially_supported: "bg-yellow-100 text-yellow-900",
  unsupported: "bg-red-100 text-red-900",
  contradicted: "bg-red-200 text-red-950",
  unverified: "bg-stone-200 text-stone-900",
  integrity_failure: "bg-orange-100 text-orange-900",
};

const RUN_STYLE: Record<RunStatus, string> = {
  pending: "bg-stone-200",
  running: "bg-blue-100",
  awaiting_approval: "bg-amber-100",
  completed: "bg-green-100",
  rejected: "bg-red-100",
  failed: "bg-red-200",
  cancelled: "bg-stone-300",
};

export function Badge({ status }: { status: AssertionStatus | RunStatus }) {
  const style =
    status in ASSERTION_STYLE
      ? ASSERTION_STYLE[status as AssertionStatus]
      : RUN_STYLE[status as RunStatus];
  return (
    <span className={`rounded px-2 py-0.5 text-xs font-medium ${style}`}>
      {status.replace("_", " ")}
    </span>
  );
}

export function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mt-6">
      <h2 className="mb-2 text-base font-semibold">{title}</h2>
      {children}
    </section>
  );
}

export function ErrorText({ error }: { error: string | null }) {
  return error ? (
    <p role="alert" className="text-sm text-red-700">
      {error}
    </p>
  ) : null;
}
