"""Builds a role's matter context for a workflow step (LEX-004).

The step's authorization is revalidated immediately before the context is read; the
package records the context version and the hash of every entry it showed; the run is
recorded as a user of every approved item it read (in the same transaction), so a later
change to one invalidates the run's approvals, including gates it has not reached yet.
"""

import uuid

from lexgraph.context.assembler import AssemblyRequest, assemble
from lexgraph.context.conversations import conversation_history
from lexgraph.context.model import AssembledContext, ContextRole
from lexgraph.context.store import load_approved
from lexgraph.persistence.database import Database
from lexgraph.persistence.snapshots import SnapshotRepository
from lexgraph.workflows.model import StepContext

PLANNER_CONTEXT_TOKENS = 3000


async def matter_context(
    ctx: StepContext,
    database: Database,
    request: tuple[ContextRole, str],
    conversation_id: uuid.UUID | None,
) -> AssembledContext:
    role, query = request
    await ctx.checkpoint()
    version, items = await load_approved(database, ctx.tenant_id, ctx.matter_id, ctx.run_id)
    history = (
        await conversation_history(
            database, ctx.tenant_id, ctx.matter_id, conversation_id, ctx.run_id
        )
        if conversation_id is not None
        else []
    )
    snapshot_versions = set(await SnapshotRepository(database).version_ids(ctx.snapshot_id))
    assembled = assemble(
        AssemblyRequest(
            role=role,
            query=query,
            budget_tokens=PLANNER_CONTEXT_TOKENS,
            snapshot_versions=snapshot_versions,
        ),
        version,
        items,
        history,
    )
    return assembled


def context_note(version: int | None, shown: int, omitted: dict[str, int]) -> str:
    if version is None:
        return "No matter context was used."
    withheld = "; ".join(f"{n} {reason}" for reason, n in sorted(omitted.items()) if n)
    return f"Planned with matter context version {version}: {shown} approved entries shown" + (
        f"; withheld: {withheld}." if withheld else "."
    )
