// Typed API client. Session auth uses an HttpOnly cookie; every request sends the CSRF
// header (the server requires it on state-changing requests).
import type {
  AuditEntry,
  LimitedDenials,
  Actor,
  Comparison,
  Conversation,
  ConversationMessage,
  DocumentView,
  Inbox,
  Matter,
  Neighbor,
  NewReview,
  ReviewOutcome,
  ReviewRecord,
  ReviewTarget,
  MessagePage,
  RouteDecision,
  Run,
  RunDetail,
  SearchResult,
  StoredSummary,
} from "./types";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const response = await fetch(`/api${path}`, {
    method,
    credentials: "same-origin",
    headers: {
      "X-LexGraph-CSRF": "1",
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const parsed = (await response.json()) as { detail?: unknown };
      if (typeof parsed.detail === "string") detail = parsed.detail;
    } catch {
      // Non-JSON error body: keep the status text.
    }
    throw new ApiError(response.status, detail);
  }
  return response.status === 204 ? (undefined as T) : ((await response.json()) as T);
}

const q = encodeURIComponent;
export const AUDIT_PAGE_SIZE = 100;

export const api = {
  login: (email: string, password: string) =>
    request<Actor>("POST", "/auth/login", { email, password }),
  logout: () => request<undefined>("POST", "/auth/logout"),
  me: () => request<Actor>("GET", "/auth/me"),
  matters: () => request<Matter[]>("GET", "/matters"),
  createMatter: (name: string) => request<Matter>("POST", "/matters", { name }),
  runs: (matterId: string) => request<Run[]>("GET", `/matters/${q(matterId)}/runs`),
  startRun: (matterId: string, workflowType: string, payload: Record<string, unknown>) =>
    request<Run>("POST", `/matters/${q(matterId)}/runs`, {
      workflow_type: workflowType,
      payload,
    }),
  run: (runId: string) => request<RunDetail>("GET", `/runs/${q(runId)}`),
  cancel: (runId: string) => request<undefined>("POST", `/runs/${q(runId)}/cancel`),
  rewind: (runId: string, stepIndex: number) =>
    request<unknown>("POST", `/runs/${q(runId)}/rewind`, { step_index: stepIndex }),
  decide: (gateId: string, approve: boolean, subjectSha256: string, rationale: string) =>
    request<{ status: string }>("POST", `/gates/${q(gateId)}/decision`, {
      approve,
      subject_sha256: subjectSha256,
      rationale,
    }),
  reviewTargets: (runId: string) =>
    request<ReviewTarget[]>("GET", `/runs/${q(runId)}/review-targets`),
  runReviews: (runId: string) => request<ReviewRecord[]>("GET", `/runs/${q(runId)}/reviews`),
  matterReviews: (matterId: string) =>
    request<ReviewRecord[]>("GET", `/matters/${q(matterId)}/reviews`),
  submitReview: (review: NewReview) => request<ReviewOutcome>("POST", "/reviews", review),
  document: (versionId: string) => request<DocumentView>("GET", `/documents/${q(versionId)}`),
  // LEX-010 workspace.
  route: (text: string) => request<RouteDecision>("POST", "/chat/route", { text }),
  inbox: () => request<Inbox>("GET", "/inbox"),
  conversations: (matterId: string) =>
    request<Conversation[]>("GET", `/matters/${q(matterId)}/conversations`),
  createConversation: (matterId: string, title: string) =>
    request<Conversation>("POST", `/matters/${q(matterId)}/conversations`, { title }),
  messages: (conversationId: string) =>
    request<MessagePage>("GET", `/conversations/${q(conversationId)}/messages`),
  postMessage: (
    conversationId: string,
    body: { text: string; research?: boolean; run_id?: string },
  ) =>
    request<{ message: ConversationMessage; run_id: string | null }>(
      "POST",
      `/conversations/${q(conversationId)}/messages`,
      body,
    ),
  compare: (left: string, right: string) =>
    request<Comparison>("GET", `/compare?left=${q(left)}&right=${q(right)}`),
  summary: (matterId: string, versionId: string) =>
    request<StoredSummary>("GET", `/matters/${q(matterId)}/summaries?version_id=${q(versionId)}`),
  search: (text: string) => request<SearchResult>("GET", `/search?q=${q(text)}`),
  neighbors: (key: string, direction: "in" | "out") =>
    request<Neighbor[]>("GET", `/graph/neighbors?key=${q(key)}&direction=${direction}`),
  audit: (action: string, before: number | null) =>
    request<AuditEntry[]>(
      "GET",
      `/admin/audit?limit=${String(AUDIT_PAGE_SIZE)}` +
        (before === null ? "" : `&before=${String(before)}`) +
        (action ? `&action=${q(action)}` : ""),
    ),
  limitedDenials: () => request<LimitedDenials[]>("GET", "/admin/audit/limited-denials"),
};
