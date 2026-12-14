"""Research experiments E6-E8 (LEX-011): run each benchmark question through the research
workflow, exactly as an attorney's run, and record what each experiment's acceptance rule
would have accepted. Scoring is ``evaluation/research.py``.

One run per case serves all three experiments, because they differ only in which checks
decide acceptance: the drafted findings, the independent verifier and the contrary recheck
all come from the same run. Runs use the normal budgets, gates and audit trail, in a matter
that is marked as an evaluation matter. Nothing is approved: once observed, a run is
cancelled, which invalidates its gate and keeps its outputs. A run that fails is reported
as failed, never scored.
"""

import asyncio
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from lexgraph.agents.recheck import Recheck
from lexgraph.agents.research import AgentServices, Planned, Verification
from lexgraph.agents.verify import AssertionStatus, QuoteResult
from lexgraph.common.errors import InvalidIdentifierError, PolicyViolationError
from lexgraph.common.ids import parse_evidence_id
from lexgraph.context.store import load_approved
from lexgraph.evaluation.benchmark import Benchmark, ResearchCase
from lexgraph.evaluation.manifest import ResearchSetup
from lexgraph.evaluation.research import (
    ObservedAssertion,
    ResearchEvidence,
    ResearchObservation,
    Withheld,
)
from lexgraph.evaluation.runner import backend_models
from lexgraph.security.model import Actor
from lexgraph.security.store import SecurityRepository
from lexgraph.workflows.engine import WorkflowEngine
from lexgraph.workflows.model import TERMINAL, BudgetLimits, RunRequest, RunStatus
from lexgraph.workflows.store import RunRecord, WorkflowStore

WORKFLOW = "research"
# Evaluation never runs in a client's matter: its name must start with this marker.
MATTER_MARKER = "EVALUATION: "
POLL_SECONDS = 0.5  # while another worker holds the run
_POSITIVE = (AssertionStatus.SUPPORTED, AssertionStatus.PARTIALLY_SUPPORTED)
_SETTLED = TERMINAL | {RunStatus.AWAITING_APPROVAL}


def _paragraphs(quotes: Sequence[QuoteResult]) -> list[str]:
    found = []
    for quote in quotes:
        if not quote.passed:
            continue
        try:
            found.append(parse_evidence_id(quote.evidence_id).paragraph_id)
        except InvalidIdentifierError:
            continue  # a malformed id never verifies; it supports nothing
    return sorted(set(found))


def _withheld(recheck: Recheck) -> dict[int, Withheld]:
    """Assertions the contrary recheck flags for the attorney, and why. The full system does
    not let them stand unqualified."""
    reasons = {
        AssertionStatus.CONTRADICTED: Withheld.CONTRADICTED,
        AssertionStatus.UNVERIFIED: Withheld.NO_VERDICT,
    }
    flagged = {c.assertion: reasons[c.status] for c in recheck.checks if c.status in reasons}
    return flagged | dict.fromkeys(recheck.not_rechecked, Withheld.NOT_RECHECKED)


def observe(case_id: str, run_id: str, outputs: Mapping[str, Any]) -> ResearchObservation:
    """Each experiment's view of one research run's stored step outputs. E6 sees only the
    author's quotations, never the verifier's. A run without a recheck step has no E8."""
    if "verify" not in outputs:
        return ResearchObservation(case_id=case_id, run_id=run_id, failed="no verify step")
    drafted, verified = [], []
    for a in Verification.model_validate(outputs["verify"]).assertions:
        quotes_hold = bool(a.support) and all(q.passed for q in a.support)
        drafted.append(
            ObservedAssertion(
                text=a.text, accepted=quotes_hold, paragraph_ids=_paragraphs(a.support)
            )
        )
        verified.append(
            ObservedAssertion(
                text=a.text,
                accepted=a.status in _POSITIVE,
                paragraph_ids=_paragraphs([*a.support, *a.verifier_quotes]),
            )
        )
    views = {"E6": drafted, "E7": verified}
    recheck = Recheck.model_validate(outputs["recheck"]) if "recheck" in outputs else None
    if recheck is not None:
        withheld = _withheld(recheck)
        views["E8"] = [
            a.model_copy(update={"accepted": False, "withheld": withheld[i]})
            if a.accepted and i in withheld
            else a
            for i, a in enumerate(verified)
        ]
    return ResearchObservation(
        case_id=case_id,
        run_id=run_id,
        by_experiment=views,
        recheck_skipped=recheck.skipped_reason if recheck else None,
    )


@dataclass(frozen=True, slots=True)
class ResearchHarness:
    """Where the evaluation runs. ``services`` are the ones ``engine`` was built with."""

    engine: WorkflowEngine
    services: AgentServices
    security: SecurityRepository
    actor: Actor
    matter_id: uuid.UUID
    snapshot_id: int
    limits: BudgetLimits = field(default_factory=BudgetLimits)
    timeout_seconds: float = 1800.0  # per case; a run not settled by then is cancelled

    async def run(self, benchmark: Benchmark, *, allow_test: bool = False) -> ResearchEvidence:
        """Run the benchmark's research cases in order, one at a time."""
        await self._require_evaluation_matter()
        setup = await self._setup()
        cases = benchmark.select(ResearchCase, allow_test=allow_test)
        observations = {c.case_id: await self._observe_case(c, setup) for c in cases}
        return ResearchEvidence(setup=setup, observations=observations)

    async def _require_evaluation_matter(self) -> None:
        names = {m["matter_id"]: m["name"] for m in await self.security.matters_for(self.actor)}
        if not str(names.get(self.matter_id, "")).startswith(MATTER_MARKER):
            raise PolicyViolationError(
                f"evaluation runs need a matter whose name starts with {MATTER_MARKER!r}"
            )

    async def _setup(self) -> ResearchSetup:
        gateway, retrieval = self.services.gateway, self.services.retrieval
        context_version, _items = await load_approved(
            self.services.database, self.actor.tenant_id, self.matter_id, None
        )
        return ResearchSetup(
            workflow_version=self.engine.current_version(WORKFLOW),
            snapshot_id=self.snapshot_id,
            context_version=context_version,
            models={**backend_models(retrieval.backends), **gateway.models()},
            prompts=gateway.prompts.hashes,
            retrieval=retrieval.config.model_dump(mode="json"),
            budget=self.limits.model_dump(),
        )

    async def _observe_case(self, case: ResearchCase, setup: ResearchSetup) -> ResearchObservation:
        request = RunRequest(
            matter_id=self.matter_id,
            workflow_type=WORKFLOW,
            payload={"question": case.question},
            snapshot_id=self.snapshot_id,
            limits=self.limits,
        )
        run_id = await self.engine.start(self.actor, request)
        try:
            return await self._observe_run(case.case_id, run_id, setup)
        finally:
            await self._close(run_id)

    async def _observe_run(
        self, case_id: str, run_id: uuid.UUID, setup: ResearchSetup
    ) -> ResearchObservation:
        run, failed = await self._settle(run_id), None
        outputs = await WorkflowStore(self.services.database).outputs(run_id)
        if run.status is not RunStatus.AWAITING_APPROVAL:
            failed = f"run {run.status.value}: {run.error or 'did not reach its report in time'}"
        elif Planned.model_validate(outputs["plan"]).context_version != setup.context_version:
            failed = "the evaluation matter's context changed during the evaluation"
        if failed is not None:
            return ResearchObservation(case_id=case_id, run_id=str(run_id), failed=failed)
        return observe(case_id, str(run_id), outputs)

    async def _settle(self, run_id: uuid.UUID) -> RunRecord:
        """Execute this run, and only this run, until it stops or the time limit passes.
        The engine bounds each step's retries; another worker may also execute it. A run
        interrupted here keeps its lease: :meth:`_close` marks it to be cancelled, so whoever
        claims it after the lease expires only closes it."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout_seconds
        run = await self.engine.get_run(self.actor, run_id)
        while run.status not in _SETTLED and loop.time() < deadline:
            try:
                async with asyncio.timeout_at(deadline) as limit:
                    if await self.engine.run_next(run_id) is None:
                        await asyncio.sleep(POLL_SECONDS)
            except TimeoutError:
                if not limit.expired():
                    raise  # not the time limit of the case
            run = await self.engine.get_run(self.actor, run_id)
        return run

    async def _close(self, run_id: uuid.UUID) -> None:
        """Leave nothing behind: no pending run to spend budget, no gate in the inbox."""
        run = await self.engine.get_run(self.actor, run_id)
        if run.status not in TERMINAL:
            await self.engine.cancel(self.actor, run_id)
