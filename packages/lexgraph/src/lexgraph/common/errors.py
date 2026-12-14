"""Error hierarchy shared by every LexGraph component.

Errors are raised, never swallowed: callers either handle a specific subclass or let it
propagate to a boundary (API handler, workflow step) that records it.
"""


class LexGraphError(Exception):
    """Base class for all LexGraph errors."""


class InvalidIdentifierError(LexGraphError, ValueError):
    """An identifier does not match its required grammar."""


class InvalidTextError(LexGraphError, ValueError):
    """Text that cannot be stored or processed (e.g. it contains a NUL character)."""


class IntegrityError(LexGraphError):
    """Stored content does not match its recorded hash or offsets."""


class UnknownEvidenceError(LexGraphError):
    """An evidence identifier is well-formed but does not resolve to stored evidence."""


class PolicyViolationError(LexGraphError):
    """An operation was denied by a deterministic policy."""


class BudgetExceededError(LexGraphError):
    """An execution budget (steps, tokens, cost, time, retries) was exhausted."""


class InvalidTransitionError(LexGraphError):
    """A state machine was asked to make a transition that is not allowed."""


class ApprovalError(LexGraphError):
    """An approval decision was rejected, or a required approval is missing."""


class AuthenticationError(LexGraphError):
    """Credentials or session are invalid. Messages never reveal which part was wrong."""


class AuthorizationError(LexGraphError):
    """The actor lacks the permission, or the resource is outside the actor's tenant/matter."""


class RunCancelledError(LexGraphError):
    """A workflow run was cancelled while one of its steps was executing."""
