"""Matter conversations: the attorney's questions and follow-ups, linked to the runs they
started. Messages are immutable and ordered; each records the matter's context version at
the time it was written. Tenant and matter membership are checked on every read and write.
"""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from lexgraph.common.errors import AuthorizationError
from lexgraph.context.assembler import Message
from lexgraph.context.store import ContextError
from lexgraph.persistence.database import Connection, Database
from lexgraph.security.model import Actor, Permission
from lexgraph.security.store import SecurityRepository, audit

MAX_PAGE = 200
HISTORY_MESSAGES = 20  # earlier attorney messages offered to a follow-up's context


class Conversation(BaseModel):
    model_config = ConfigDict(frozen=True)

    conversation_id: uuid.UUID
    matter_id: uuid.UUID
    title: str
    created_by: uuid.UUID
    created_at: datetime


class ConversationMessage(BaseModel):
    model_config = ConfigDict(frozen=True)

    message_id: uuid.UUID
    conversation_id: uuid.UUID
    seq: int
    role: str
    text: str
    run_id: uuid.UUID | None
    in_reply_to: uuid.UUID | None
    context_version: int
    author: uuid.UUID | None
    created_at: datetime


class NewMessage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str = Field(min_length=1, max_length=8000)
    in_reply_to: uuid.UUID | None = None


class MessagePage(BaseModel):
    model_config = ConfigDict(frozen=True)

    messages: list[ConversationMessage]
    truncated: bool  # earlier messages exist: request them with ``before``


class ConversationStore:
    def __init__(self, database: Database, security: SecurityRepository) -> None:
        self._db = database
        self._security = security

    async def create(self, actor: Actor, matter_id: uuid.UUID, title: str) -> Conversation:
        await self._security.require_matter(actor, matter_id, Permission.RUN_WORKFLOW)
        conversation_id = uuid.uuid4()
        async with self._db.transaction() as conn:
            row = await (
                await conn.execute(
                    "INSERT INTO conversations (conversation_id, tenant_id, matter_id, title,"
                    " created_by) VALUES (%s, %s, %s, %s, %s) RETURNING *",
                    (conversation_id, actor.tenant_id, matter_id, title, actor.user_id),
                )
            ).fetchone()
            await audit(conn, actor, "conversation.create", str(conversation_id))
        return Conversation.model_validate(row)

    async def for_matter(self, actor: Actor, matter_id: uuid.UUID) -> list[Conversation]:
        await self._security.require_matter(actor, matter_id, Permission.VIEW_MATTER)
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(
                    "SELECT * FROM conversations WHERE tenant_id = %s AND matter_id = %s"
                    " ORDER BY created_at DESC, conversation_id LIMIT %s",
                    (actor.tenant_id, matter_id, MAX_PAGE),
                )
            ).fetchall()
        return [Conversation.model_validate(r) for r in rows]

    async def add_message(
        self,
        actor: Actor,
        conversation_id: uuid.UUID,
        message: NewMessage,
        run_id: uuid.UUID | None = None,
    ) -> ConversationMessage:
        """Record an attorney's message, optionally with the run it started."""
        conversation = await self.get(actor, conversation_id, Permission.RUN_WORKFLOW)
        async with self._db.transaction() as conn:
            await conn.execute(
                "SELECT 1 FROM conversations WHERE conversation_id = %s FOR UPDATE",
                (conversation_id,),
            )
            if run_id is not None:  # serializes linking one run from two conversations
                await conn.execute(
                    "SELECT 1 FROM workflow_runs WHERE run_id = %s FOR UPDATE", (run_id,)
                )
            await _check_links(conn, conversation, message.in_reply_to, run_id, actor.user_id)
            row = await (
                await conn.execute(
                    "INSERT INTO conversation_messages (message_id, conversation_id, seq, role,"
                    " text, run_id, in_reply_to, context_version, author)"
                    " SELECT %s, %s, coalesce(max(seq), 0) + 1, 'attorney', %s, %s, %s,"
                    "  (SELECT context_version FROM matters WHERE matter_id = %s), %s"
                    " FROM conversation_messages WHERE conversation_id = %s RETURNING *",
                    (
                        uuid.uuid4(),
                        conversation_id,
                        message.text,
                        run_id,
                        message.in_reply_to,
                        conversation.matter_id,
                        actor.user_id,
                        conversation_id,
                    ),
                )
            ).fetchone()
        return ConversationMessage.model_validate(row)

    async def check_message(
        self, actor: Actor, conversation_id: uuid.UUID, message: NewMessage
    ) -> Conversation:
        """Validate a message before anything is started on its behalf (e.g. a run)."""
        conversation = await self.get(actor, conversation_id, Permission.RUN_WORKFLOW)
        async with self._db.transaction() as conn:
            await _check_links(conn, conversation, message.in_reply_to, None, actor.user_id)
        return conversation

    async def messages(
        self, actor: Actor, conversation_id: uuid.UUID, before: int | None = None
    ) -> MessagePage:
        """The latest messages (before sequence ``before``), oldest first."""
        await self.get(actor, conversation_id, Permission.VIEW_MATTER)
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(
                    "SELECT * FROM conversation_messages WHERE conversation_id = %s"
                    " AND seq < %s ORDER BY seq DESC LIMIT %s",
                    (conversation_id, before or 2**31 - 1, MAX_PAGE + 1),
                )
            ).fetchall()
        page = [ConversationMessage.model_validate(r) for r in rows[:MAX_PAGE]]
        return MessagePage(messages=page[::-1], truncated=len(rows) > MAX_PAGE)

    async def get(
        self,
        actor: Actor,
        conversation_id: uuid.UUID,
        permission: Permission = Permission.VIEW_MATTER,
    ) -> Conversation:
        actor.require(permission)
        async with self._db.transaction() as conn:
            row = await (
                await conn.execute(
                    "SELECT * FROM conversations WHERE conversation_id = %s AND tenant_id = %s",
                    (conversation_id, actor.tenant_id),
                )
            ).fetchone()
        if row is None:
            raise AuthorizationError("conversation not found")
        conversation = Conversation.model_validate(row)
        await self._security.require_matter(actor, conversation.matter_id, permission)
        return conversation


async def _check_links(
    conn: Connection,
    conversation: Conversation,
    in_reply_to: uuid.UUID | None,
    run_id: uuid.UUID | None,
    author: uuid.UUID,
) -> None:
    """The replied-to message is in the conversation; a linked run is in its matter, was
    started by the message's author, and is not linked to another message."""
    checks: list[tuple[str, tuple[Any, ...], str]] = []
    if in_reply_to is not None:
        checks.append(
            (
                "SELECT 1 FROM conversation_messages"
                " WHERE message_id = %s AND conversation_id = %s",
                (in_reply_to, conversation.conversation_id),
                "the replied-to message is not in this conversation",
            )
        )
    if run_id is not None:
        checks.append(
            (
                "SELECT 1 FROM workflow_runs r JOIN conversations c ON c.matter_id = r.matter_id"
                " AND c.tenant_id = r.tenant_id WHERE r.run_id = %s AND c.conversation_id = %s"
                " AND r.created_by = %s AND NOT EXISTS"
                " (SELECT 1 FROM conversation_messages m WHERE m.run_id = r.run_id)",
                (run_id, conversation.conversation_id, author),
                "the run is not one you started in this conversation's matter, or it is"
                " already linked to a message",
            )
        )
    for statement, params, message in checks:
        if await (await conn.execute(statement, params)).fetchone() is None:
            raise ContextError(message)


async def conversation_history(
    database: Database,
    tenant_id: str,
    matter_id: uuid.UUID,
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
) -> list[Message]:
    """The attorney's latest messages written before ``run_id`` started, oldest first, for a
    workflow step of that run in this matter (which revalidates its authorization before
    calling). Bounding by the run's start keeps the history reproducible on a retry or rewind
    and excludes the message that started the run (written after it). A conversation outside
    the tenant or matter is invalid input to the run."""
    async with database.transaction() as conn:
        found = await (
            await conn.execute(
                "SELECT 1 FROM conversations WHERE conversation_id = %s AND tenant_id = %s"
                " AND matter_id = %s",
                (conversation_id, tenant_id, matter_id),
            )
        ).fetchone()
        if found is None:
            raise ContextError("the conversation is not in this run's matter")
        rows = await (
            await conn.execute(
                "SELECT m.message_id, m.text FROM conversation_messages m"
                " WHERE m.conversation_id = %s AND m.role = 'attorney'"
                " AND m.run_id IS DISTINCT FROM %s"
                " AND m.created_at < (SELECT created_at FROM workflow_runs WHERE run_id = %s)"
                " ORDER BY m.seq DESC LIMIT %s",
                (conversation_id, run_id, run_id, HISTORY_MESSAGES),
            )
        ).fetchall()
    return [Message(message_id=r["message_id"], text=r["text"]) for r in reversed(rows)]
