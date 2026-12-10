# ADR-0005: OpenAI-compatible model gateway with role routing and client-side validation

- Status: accepted (provider choice remains OPEN-6)
- Date: 2026-12-08

## Context

Agents must call models through one controlled path that enforces budgets, timeouts,
bounded retries, versioned prompts and validated structured output. Runtime providers are
not yet approved (OPEN-6), and self-hosting must remain possible.

## Decision

- **Single protocol.** `ChatBackend` is one protocol, implemented by `OpenAICompatibleChat`
  over `httpx`. The OpenAI-compatible `/chat/completions` API is served by hosted providers
  and by self-hosted servers (vLLM, Ollama), so the provider is configuration.
- **Routing by role.** A JSON file (`LEXGRAPH_MODEL_ROUTES`) routes each role to a model.
  API keys are referenced by environment-variable name only. The evidence verifier must
  use a different model from the assertion extractor.
- **Client-side validation.** Output is validated with Pydantic, whether or not the server
  enforces JSON schema. There is at most `invalid_output_retries` corrective retry, then
  failure; output is never repaired.
- **Versioned prompts.** Prompts are versioned TOML files. Untrusted text enters prompts
  only through delimited evidence blocks.
- **Audit records.** Every attempt produces a `ModelCallRecord`: prompt key and hash, input
  and output hashes, tokens and latency. It is persisted with the step.

## Alternatives considered

- LiteLLM. Broad provider coverage, but a large dependency surface. A thin protocol plus
  one HTTP client meets current needs.
- Native provider SDKs. Add a `ChatBackend` implementation when a chosen provider's native
  API offers accuracy-relevant features, such as strict structured output, that its
  OpenAI-compatible endpoint lacks.
- MCP for tools. Agents do not call tools autonomously in the current workflows. The
  orchestrator invokes deterministic services directly, and `ToolRegistry` enforces
  per-agent allowlists where tool use is added. An MCP adapter is deferred until a
  workflow needs external tool servers.
