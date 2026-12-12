"""Graph storage interface and its Neo4j implementation.

``GraphStore`` is the only graph API the rest of the system uses, so Neo4j can be replaced
(e.g. by PostgreSQL tables) without touching callers. Labels and relationship types are
interpolated only from validated enums; every value is a query parameter.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol

from neo4j import AsyncDriver, AsyncGraphDatabase, AsyncManagedTransaction

from lexgraph.ontology.schema import (
    Edge,
    EdgeProvenance,
    ExtractionMethod,
    Node,
    NodeType,
    RelationType,
    ReviewStatus,
)


class Direction(StrEnum):
    OUT = "out"
    IN = "in"


@dataclass(frozen=True, slots=True)
class Neighbor:
    node: Node
    relation: RelationType
    direction: Direction
    provenance: EdgeProvenance
    party: str | None


class GraphStore(Protocol):
    async def replace_document_graph(
        self, decision_key: str, nodes: Sequence[Node], edges: Sequence[Edge]
    ) -> None: ...

    async def add_interpretive(self, nodes: Sequence[Node], edges: Sequence[Edge]) -> None: ...

    async def neighbors(
        self,
        key: str,
        direction: Direction,
        relations: Sequence[RelationType] | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Neighbor]: ...

    async def get_node(self, key: str) -> Node | None: ...


def _node_props(node: Node) -> dict[str, Any]:
    return node.model_dump(mode="json")


def _edge_props(edge: Edge) -> dict[str, Any]:
    prov = edge.provenance
    return {
        "source": edge.source,
        "target": edge.target,
        "edge_id": edge.edge_id,
        "props": {
            "edge_id": edge.edge_id,
            "method": prov.method.value,
            "review_status": prov.review_status.value,
            "evidence_ids": list(prov.evidence_ids),
            "extraction_run_id": prov.extraction_run_id,
            "model_id": prov.model_id,
            "prompt_version": prov.prompt_version,
            "created_at": prov.created_at.isoformat(),
            "party": edge.party,
        },
    }


def _node_from(props: dict[str, Any]) -> Node:
    return Node.model_validate({k: props.get(k) for k in Node.model_fields})


def _provenance_from(props: dict[str, Any]) -> EdgeProvenance:
    return EdgeProvenance(
        method=ExtractionMethod(props["method"]),
        review_status=ReviewStatus(props["review_status"]),
        evidence_ids=tuple(props.get("evidence_ids") or ()),
        extraction_run_id=props.get("extraction_run_id"),
        model_id=props.get("model_id"),
        prompt_version=props.get("prompt_version"),
        created_at=datetime.fromisoformat(props["created_at"]),
    )


async def _merge_nodes(
    tx: AsyncManagedTransaction, nodes: Sequence[Node], owned: frozenset[str] | None = None
) -> None:
    """Merge nodes. A node not in ``owned`` (e.g. a decision this document only cites) is
    created if missing but never overwritten: its label belongs to its own document
    (regression: a citing paragraph's text replaced the cited decision's title)."""
    for node_type in NodeType:
        batch = [_node_props(n) for n in nodes if n.type is node_type]
        own = [n for n in batch if owned is None or n["key"] in owned]
        cited = [n for n in batch if owned is not None and n["key"] not in owned]
        if own:
            await tx.run(
                "UNWIND $batch AS n MERGE (e:Entity {key: n.key})"
                f" SET e += n, e:{node_type.value}",
                batch=own,
            )
        if cited:
            await tx.run(
                "UNWIND $batch AS n MERGE (e:Entity {key: n.key})"
                f" ON CREATE SET e += n SET e:{node_type.value}",
                batch=cited,
            )


async def _merge_edges(tx: AsyncManagedTransaction, edges: Sequence[Edge]) -> None:
    for relation in RelationType:
        batch = [_edge_props(e) for e in edges if e.relation is relation]
        if batch:
            await tx.run(
                "UNWIND $batch AS e MATCH (a:Entity {key: e.source})"
                " MATCH (b:Entity {key: e.target})"
                f" MERGE (a)-[r:{relation.value} {{edge_id: e.edge_id}}]->(b) SET r += e.props",
                batch=batch,
            )


class Neo4jGraphStore:
    def __init__(self, driver: AsyncDriver, database: str = "neo4j") -> None:
        self._driver = driver
        self._database = database

    @classmethod
    def connect(cls, uri: str, user: str, password: str) -> "Neo4jGraphStore":
        return cls(AsyncGraphDatabase.driver(uri, auth=(user, password)))

    async def close(self) -> None:
        await self._driver.close()

    async def ensure_schema(self) -> None:
        await self._driver.execute_query(
            "CREATE CONSTRAINT entity_key IF NOT EXISTS FOR (e:Entity) REQUIRE e.key IS UNIQUE",
            database_=self._database,
        )

    async def ping(self) -> bool:
        await self._driver.verify_connectivity()
        return True

    async def replace_document_graph(
        self, decision_key: str, nodes: Sequence[Node], edges: Sequence[Edge]
    ) -> None:
        """Atomically replace the decision's deterministic structure; keep interpretive edges."""
        keep = [n.key for n in nodes if n.type is NodeType.PARAGRAPH]

        async def work(tx: AsyncManagedTransaction) -> None:
            await tx.run(
                "MATCH (d:Entity {key: $key})-[:HAS_PARAGRAPH]->(p:Paragraph)"
                " WHERE NOT p.key IN $keep"
                " AND NOT EXISTS { (p)-[r]-() WHERE r.method <> 'deterministic' }"
                " DETACH DELETE p",
                key=decision_key,
                keep=keep,
            )
            await tx.run(
                "MATCH (d:Entity {key: $key})-[:HAS_PARAGRAPH]->(p:Paragraph)-[r:CITES]->()"
                " DELETE r",
                key=decision_key,
            )
            await _merge_nodes(tx, nodes, frozenset([decision_key, *keep]))
            await _merge_edges(tx, edges)

        async with self._driver.session(database=self._database) as session:
            await session.execute_write(work)

    async def add_interpretive(self, nodes: Sequence[Node], edges: Sequence[Edge]) -> None:
        if any(e.provenance.method is ExtractionMethod.DETERMINISTIC for e in edges):
            raise ValueError("deterministic edges are written only by replace_document_graph")

        async def work(tx: AsyncManagedTransaction) -> None:
            await _merge_nodes(tx, nodes)
            await _merge_edges(tx, edges)

        async with self._driver.session(database=self._database) as session:
            await session.execute_write(work)

    async def neighbors(
        self,
        key: str,
        direction: Direction,
        relations: Sequence[RelationType] | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Neighbor]:
        """One page of neighbors in a stable order (neighbor key, then edge id)."""
        pattern = "(n)-[r]->(m)" if direction is Direction.OUT else "(n)<-[r]-(m)"
        records, _, _ = await self._driver.execute_query(
            f"MATCH (n:Entity {{key: $key}}) MATCH {pattern}"
            " WHERE $relations IS NULL OR type(r) IN $relations"
            " RETURN properties(m) AS node, type(r) AS relation, properties(r) AS edge"
            " ORDER BY m.key, r.edge_id SKIP $offset LIMIT $limit",
            key=key,
            relations=[r.value for r in relations] if relations else None,
            limit=limit,
            offset=offset,
            database_=self._database,
        )
        return [
            Neighbor(
                node=_node_from(record["node"]),
                relation=RelationType(record["relation"]),
                direction=direction,
                provenance=_provenance_from(record["edge"]),
                party=record["edge"].get("party"),
            )
            for record in records
        ]

    async def get_node(self, key: str) -> Node | None:
        records, _, _ = await self._driver.execute_query(
            "MATCH (n:Entity {key: $key}) RETURN properties(n) AS node",
            key=key,
            database_=self._database,
        )
        return _node_from(records[0]["node"]) if records else None
