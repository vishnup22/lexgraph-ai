"""Live PostgreSQL tests for matter context and conversations (LEX-004)."""

import uuid
from dataclasses import dataclass

import psycopg
import pytest
from pydantic import SecretStr

from lexgraph.common.errors import ApprovalError, AuthorizationError
from lexgraph.context import conversations as conversations_module
from lexgraph.context.conversations import ConversationStore, NewMessage, conversation_history
from lexgraph.context.model import ContextKind, Decision, ItemStatus, NewItem
from lexgraph.context.store import ContextError, MatterContextStore, load_approved
from lexgraph.persistence.database import Database
from lexgraph.security.model import Actor, Role
from lexgraph.security.store import NewUser, SecurityRepository

pytestmark = pytest.mark.anyio
PASSWORD = "correct horse battery staple"  # noqa: S105 - test-only credential


@dataclass
class World:
    store: MatterContextStore
    talk: ConversationStore
    security: SecurityRepository
    attorney: Actor
    paralegal: Actor
    viewer: Actor
    outsider: Actor  # same tenant, not a member of the matter
    other_firm: Actor
    matter: uuid.UUID
    sibling: uuid.UUID  # another matter of the same tenant


async def _user(security: SecurityRepository, tenant: str, email: str, role: Role) -> Actor:
    await security.create_user(
        None,
        NewUser(tenant_id=tenant, email=email, name=email, role=role, password=SecretStr(PASSWORD)),
    )
    return (await security.login(email, PASSWORD))[1]


@pytest.fixture
async def world(database: Database) -> World:
    security = SecurityRepository(database)
    await security.create_tenant("firm-a", "A")
    await security.create_tenant("firm-b", "B")
    attorney = await _user(security, "firm-a", "atty@a.example", Role.ATTORNEY)
    paralegal = await _user(security, "firm-a", "para@a.example", Role.PARALEGAL)
    viewer = await _user(security, "firm-a", "view@a.example", Role.VIEWER)
    outsider = await _user(security, "firm-a", "other@a.example", Role.ATTORNEY)
    other_firm = await _user(security, "firm-b", "atty@b.example", Role.ATTORNEY)
    matter = await security.create_matter(attorney, "Matter")
    sibling = await security.create_matter(attorney, "Sibling")
    for member in (paralegal, viewer):
        await security.add_member(attorney, matter, member.user_id)
    await security.create_matter(other_firm, "B matter")
    return World(
        MatterContextStore(database, security),
        ConversationStore(database, security),
        security,
        attorney,
        paralegal,
        viewer,
        outsider,
        other_firm,
        matter,
        sibling,
    )


def fact(subject: str, text: str, **extra: object) -> NewItem:
    return NewItem.model_validate(
        {"kind": ContextKind.FACT, "subject": subject, "text": text, **extra}
    )


def approve(item_sha: str, approve: bool = True) -> Decision:
    return Decision(approve=approve, subject_sha256=item_sha, note="Reviewed.")


async def test_context_is_isolated_by_tenant_matter_and_membership(
    world: World, database: Database
) -> None:
    item = await world.store.add_item(world.paralegal, world.matter, fact("award", "May 3."))
    for stranger in (world.outsider, world.other_firm):
        with pytest.raises(AuthorizationError, match="not found"):
            await world.store.items(stranger, world.matter)
        with pytest.raises(AuthorizationError, match="not found"):
            await world.store.add_item(stranger, world.matter, fact("x", "y"))
        with pytest.raises(AuthorizationError, match="not found"):
            await world.store.decide(stranger, item.item_id, approve(item.content_sha256))
    assert (await world.store.items(world.attorney, world.sibling))[1] == []
    # A matter of another tenant is refused even to deterministic workflow reads.
    with pytest.raises(AuthorizationError, match="not found"):
        await load_approved(database, "firm-b", world.matter, uuid.uuid4())
    with pytest.raises(AuthorizationError):  # a viewer cannot propose
        await world.store.add_item(world.viewer, world.matter, fact("x", "y"))
    with pytest.raises(AuthorizationError):  # a paralegal cannot approve
        await world.store.decide(world.paralegal, item.item_id, approve(item.content_sha256))
    # Revoked membership: the next request is refused.
    async with database.transaction() as conn:
        await conn.execute(
            "DELETE FROM matter_members WHERE matter_id = %s AND user_id = %s",
            (world.matter, world.viewer.user_id),
        )
    with pytest.raises(AuthorizationError, match="not found"):
        await world.store.items(world.viewer, world.matter)


async def test_lifecycle_versions_and_hash_binding(world: World, database: Database) -> None:
    item = await world.store.add_item(world.attorney, world.matter, fact("award", "May 3."))
    assert (item.status, item.status_version) == (ItemStatus.PROPOSED, 1)
    assert (await load_approved(database, "firm-a", world.matter, uuid.uuid4())) == (1, [])
    with pytest.raises(ApprovalError, match="changed"):
        await world.store.decide(world.attorney, item.item_id, approve("0" * 64))
    approved = await world.store.decide(world.attorney, item.item_id, approve(item.content_sha256))
    assert (approved.status, approved.status_version) == (ItemStatus.APPROVED, 2)
    assert (await world.store.items(world.attorney, world.matter))[1] == [approved]
    with pytest.raises(ApprovalError, match="the item is approved"):
        await world.store.decide(world.attorney, item.item_id, approve(item.content_sha256))
    withdraw = Decision(
        approve=False, subject_sha256=item.content_sha256, note="Withdrawn: wrong date."
    )
    withdrawn = await world.store.decide(world.attorney, item.item_id, withdraw)
    assert withdrawn.status is ItemStatus.REJECTED
    with pytest.raises(ApprovalError, match="propose a new item"):
        await world.store.decide(world.attorney, item.item_id, approve(item.content_sha256))
    # Every version is reproducible from the history.
    statuses = {}
    for version in (0, 1, 2, 3):
        at, items = await world.store.items(world.attorney, world.matter, at_version=version)
        statuses[at] = [i.status for i in items]
    assert statuses == {
        0: [],
        1: [ItemStatus.PROPOSED],
        2: [ItemStatus.APPROVED],
        3: [ItemStatus.REJECTED],
    }
    assert (await world.store.items(world.attorney, world.matter, at_version=99))[0] == 3
    # Review regression: each decision's rationale is kept, not overwritten by the next.
    async with database.transaction() as conn:
        notes = await (
            await conn.execute(
                "SELECT version, note FROM context_events WHERE item_id = %s ORDER BY version",
                (item.item_id,),
            )
        ).fetchall()
    assert [(n["version"], n["note"]) for n in notes] == [
        (1, None),
        (2, "Reviewed."),
        (3, "Withdrawn: wrong date."),
    ]


async def test_superseding_cascades_to_dependants(world: World) -> None:
    async def approved(new: NewItem) -> uuid.UUID:
        item = await world.store.add_item(world.attorney, world.matter, new)
        await world.store.decide(world.attorney, item.item_id, approve(item.content_sha256))
        return item.item_id

    base = await approved(fact("award", "Award on May 1."))
    derived = await approved(fact("deadline", "Protest due May 11.", depends_on=(str(base),)))
    pending = await world.store.add_item(
        world.attorney, world.matter, fact("stay", "Stay applies.", depends_on=(str(derived),))
    )
    unrelated = await approved(fact("agency", "The agency is the Army."))
    replacement = await approved(fact("award", "Award on May 3.", supersedes=str(base)))

    _version, items = await world.store.items(world.attorney, world.matter)
    status = {i.item_id: i.status for i in items}
    assert status[base] is ItemStatus.SUPERSEDED
    assert status[derived] is ItemStatus.STALE
    assert status[pending.item_id] is ItemStatus.STALE  # transitively, even unapproved
    assert status[unrelated] is ItemStatus.APPROVED
    assert status[replacement] is ItemStatus.APPROVED
    with pytest.raises(ContextError, match="depend on"):
        await world.store.add_item(
            world.attorney, world.matter, fact("x", "y", depends_on=(str(derived),))
        )
    with pytest.raises(ContextError, match="same kind"):
        await world.store.add_item(
            world.attorney,
            world.matter,
            NewItem(kind=ContextKind.ISSUE, subject="a", text="b", supersedes=replacement),
        )
    with pytest.raises(ContextError, match="not in this matter"):
        await world.store.add_item(
            world.attorney, world.sibling, fact("x", "y", depends_on=(str(unrelated),))
        )


async def test_item_content_is_immutable(world: World, database: Database) -> None:
    item = await world.store.add_item(world.attorney, world.matter, fact("award", "May 3."))
    with pytest.raises(psycopg.errors.IntegrityConstraintViolation, match="immutable"):
        async with database.transaction() as conn:
            await conn.execute(
                "UPDATE context_items SET text = 'May 4.' WHERE item_id = %s", (item.item_id,)
            )


async def test_conversations_order_link_and_isolate(
    world: World, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    talk = world.talk
    conversation = await talk.create(world.paralegal, world.matter, "Protest timeliness")
    first = await talk.add_message(
        world.paralegal, conversation.conversation_id, NewMessage(text="Q1?")
    )
    second = await talk.add_message(
        world.attorney,
        conversation.conversation_id,
        NewMessage(text="Q2?", in_reply_to=first.message_id),
    )
    assert (first.seq, second.seq) == (1, 2)
    assert [c.conversation_id for c in await talk.for_matter(world.viewer, world.matter)] == [
        conversation.conversation_id
    ]
    assert await talk.for_matter(world.attorney, world.sibling) == []
    other = await talk.create(world.attorney, world.matter, "Other")
    with pytest.raises(ContextError, match="not in this conversation"):
        await talk.add_message(
            world.attorney,
            other.conversation_id,
            NewMessage(text="x", in_reply_to=first.message_id),
        )
    with pytest.raises(ContextError, match="run is not"):
        await talk.add_message(
            world.attorney, other.conversation_id, NewMessage(text="x"), run_id=uuid.uuid4()
        )
    for stranger in (world.outsider, world.other_firm):
        with pytest.raises(AuthorizationError, match="not found"):
            await talk.messages(stranger, conversation.conversation_id)
    with pytest.raises(AuthorizationError):  # a viewer reads but cannot write
        await talk.add_message(world.viewer, conversation.conversation_id, NewMessage(text="x"))

    monkeypatch.setattr(conversations_module, "MAX_PAGE", 1)
    latest = await talk.messages(world.viewer, conversation.conversation_id)
    assert ([m.text for m in latest.messages], latest.truncated) == (["Q2?"], True)
    earlier = await talk.messages(world.viewer, conversation.conversation_id, before=2)
    assert ([m.text for m in earlier.messages], earlier.truncated) == (["Q1?"], False)

    with pytest.raises(ContextError, match="not in this run's matter"):
        await conversation_history(
            database, "firm-a", world.sibling, conversation.conversation_id, uuid.uuid4()
        )
