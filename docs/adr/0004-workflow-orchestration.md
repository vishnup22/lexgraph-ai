# ADR-0004: In-house persistent workflow engine on PostgreSQL

- Status: accepted (resolves OPEN-3)
- Date: 2026-12-08

## Context

Research workflows call several models, must survive worker crashes, must stop at human
approval gates for arbitrary periods, and must leave a complete audit trail. Requirements
include budgets, cancellation, bounded retries, no recursive delegation and no unbounded
loops.

## Decision

A small engine (`lexgraph.workflows`) with:

- **Fixed workflows.** A workflow is an ordered list of typed steps. There is no dynamic
  planning of control flow and no agent-to-agent delegation.
- **Leases.** Runs are leased with `FOR UPDATE SKIP LOCKED`. Every write re-checks lease
  ownership. An expired lease is taken over by another worker, which resumes from the last
  committed step.
- **Atomic step commits.** A step's output, its context packages, its model-call records and
  the updated budget are committed in one transaction.
- **Approval gates.** A gate holds the SHA-256 of the gated output. A decision must name that
  hash, and only an attorney who is a member of the matter may decide. Rewinding a run
  supersedes the later steps and invalidates their gates.
- **Bounded retries and cancellation.** Each step is retried at most `max_attempts` times.
  Budget exhaustion is never retried. Cancellation is checked between steps.

## Alternatives considered

- Microsoft Agent Framework, LangGraph, Temporal. Each brings a runtime and concepts we
  would need to constrain back to the properties above, plus a dependency or a separate
  service (AGENTS.md §2 requires an ADR for a new service). Temporal is the strongest
  candidate if scale demands it. The `WorkflowDefinition` boundary keeps migration
  contained.

## Consequences

- Steps run sequentially within a run; parallelism comes from running several workers.
- A step may be re-executed after a crash (model calls repeated). Results are committed
  only once.
