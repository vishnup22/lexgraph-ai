# ADR-0009: MCP endpoint and provider flexibility

- Status: accepted (LEX-005)
- Date: 2026-12-12

## Context

Firms want LexGraph's verified tools inside other assistants, and want to change model,
embedding, reranking, graph and vector providers without code changes. Both must keep the
existing guarantees: tenant and matter isolation, PUBLIC-only shared corpus, snapshot
scoping, audit, and the rule that model or tool output is data, never instructions.

## Decision

- **MCP endpoint, built in-house.** `POST /mcp` speaks JSON-RPC 2.0 (`initialize`, `ping`,
  `tools/list`, `tools/call`; notifications acknowledged with 202; batches refused) over
  HTTP. It adds no new dependency and no new service.
- **Authentication by scoped tokens.** An attorney or paralegal mints a token for one
  matter and an explicit list of tools, valid for at most 90 days (`mcp_tokens`, migration
  0007). Only its SHA-256 is stored, and it is shown once. Every request re-checks expiry,
  revocation, the user being active and still a member of the matter. Users can hold at
  most 10 active tokens. Owners and administrators can revoke tokens (administrators can list
  the tenant's tokens). Every use requires the permission needed to create the token.
  Refusals and every tool call, whatever its outcome, are audited; requests are rate-limited
  per client address before any token lookup, and bodies are capped while being read.
- **Tools are read-only and deterministic**: search, get_evidence, verify_quotation,
  verify_citations, matter_context. They run in the token's tenant and matter and the
  active snapshot, and are dispatched through the existing `ToolRegistry`, whose allowlist
  is the token's tool list and which refuses any write tool. Inputs are validated; outputs
  are stored text and check results, marked as data in the server instructions and the
  tool descriptions.
- **Provider flexibility uses the existing seams.** Chat models are routed by role through
  the model-routes file (ADR-0005). Embeddings, the vector index, the reranker and the graph
  are protocol-typed backends chosen by environment configuration. The retrieval policy
  (methods, weights, depths, context window, ontology hop) can now be set in a validated
  JSON file (`LEXGRAPH_RETRIEVAL_CONFIG`). Enabling a method without its backend is
  refused at startup.

## Alternatives considered

- An MCP SDK dependency. Rejected: the protocol surface used is small, and each new
  dependency is a supply-chain and audit cost.
- Session cookies for MCP. Rejected: MCP clients are not browsers, and a cookie would grant
  the whole account rather than one matter and named tools.
- Generic plugin registries for providers. Rejected as premature: the protocols already
  isolate each backend, and only OpenAI-compatible providers are in scope.

## Consequences

- Real providers remain BLOCKED (OPEN-6). Provider switching is exercised with MOCK
  backends and configuration tests only.
- The MCP rate limit is per process (like the login limiter); a multi-instance
  deployment needs a shared limiter (LEX-012).
- Streaming transports (SSE) and MCP resources and prompts are not offered.
