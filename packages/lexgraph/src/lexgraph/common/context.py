"""Request-scoped context shared by the API and the core library (logging and audit)."""

from contextvars import ContextVar

correlation_id_var: ContextVar[str | None] = ContextVar("correlation_id", default=None)
