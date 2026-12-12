"""MCP tool output hygiene (LEX-005 review regression). MOCK retrieval backend."""

import uuid
from typing import Any

import pytest

from lexgraph.agents.tools import MatterTools, SearchInput, ToolBackends, ToolScope
from lexgraph.retrieval.types import RetrievalMethod, RetrievalTrace


class FailingRetrieval:
    """MOCK: a retrieval whose dense backend failed with an internal URL in the message."""

    async def retrieve(self, *_args: Any, **_kwargs: Any) -> tuple[list[Any], RetrievalTrace]:
        trace = RetrievalTrace(query="evaluation", methods_requested=[RetrievalMethod.DENSE])
        trace.failures[RetrievalMethod.DENSE] = "ConnectError: http://qdrant.internal:6333/x"
        return [], trace


@pytest.mark.anyio
async def test_search_never_exposes_backend_error_text() -> None:
    backends = ToolBackends(FailingRetrieval(), None, None)  # type: ignore[arg-type]
    tools = MatterTools(backends, ToolScope("firm-a", uuid.uuid4(), 1))
    output = await tools.search(SearchInput(query="evaluation"))
    assert output.failures == {"dense": "unavailable"}
    assert "qdrant" not in output.model_dump_json()
