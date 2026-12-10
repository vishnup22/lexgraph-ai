"""Graph reads: citation-network expansion and the disclosure-checked neighbor view.

Expansion: for each seed paragraph, follow CITES to its authorities, then follow CITES
backwards to other paragraphs citing those authorities. Candidates are ranked by how many
distinct authorities they share with the seeds (ties by paragraph id). Expansion returns
paragraph ids only; their text is loaded through the snapshot join, which serves PUBLIC
versions only.

Neighbor view (``shared_neighbors``): the graph may hold nodes and edges written before the
corpus became PUBLIC-only (LEX-001). Every node and edge names the corpus items it came
from: a Decision node its document, a Paragraph node its version, an edge its evidence.
A neighbor is returned only if every one of those is disclosable now (a PUBLIC version, or
a document whose latest version is PUBLIC), and nothing is returned for a queried node that
is not. Malformed references fail closed. Interpretive nodes (holdings, arguments, issues,
material facts) carry no document attribution of their own, so they are withheld (fail
closed) until they do. Decision and authority nodes are shared by every citing document and
can carry the citation text of whichever document wrote them last, so they are shown under
their canonical key instead.
This holds at read time, whatever the graph holds.
"""

from collections import Counter
from collections.abc import Sequence
from dataclasses import replace

from lexgraph.common.errors import InvalidIdentifierError
from lexgraph.common.ids import parse_evidence_id
from lexgraph.ontology.schema import Node, NodeType, RelationType
from lexgraph.ontology.store import Direction, GraphStore, Neighbor
from lexgraph.persistence.corpus import CorpusRepository
from lexgraph.retrieval.types import Hit, RetrievalMethod


async def co_citation_expansion(
    graph: GraphStore,
    seed_paragraph_ids: Sequence[str],
    *,
    k: int,
    max_authorities: int = 25,
    max_citing_per_authority: int = 50,
) -> list[Hit]:
    seeds = set(seed_paragraph_ids)
    authorities: list[str] = []
    for paragraph_id in seed_paragraph_ids:
        cited = await graph.neighbors(paragraph_id, Direction.OUT, [RelationType.CITES])
        authorities.extend(n.node.key for n in cited if n.node.key not in authorities)
    shared: Counter[str] = Counter()
    for authority in authorities[:max_authorities]:
        citing = await graph.neighbors(
            authority, Direction.IN, [RelationType.CITES], limit=max_citing_per_authority
        )
        for paragraph_id in {n.node.key for n in citing} - seeds:
            shared[paragraph_id] += 1
    ordered = sorted(shared, key=lambda pid: (-shared[pid], pid))[:k]
    return [
        Hit(paragraph_id=pid, method=RetrievalMethod.GRAPH, rank=i, score=float(shared[pid]))
        for i, pid in enumerate(ordered, start=1)
    ]


def _references(node: Node, evidence_ids: Sequence[str]) -> set[str] | None:
    """Corpus version and document ids a node (and its edge's evidence) discloses; None if
    any reference is malformed."""
    try:
        refs = {parse_evidence_id(e).version_id for e in evidence_ids}
        if node.type is NodeType.PARAGRAPH:
            refs.add(parse_evidence_id(node.key).version_id)
    except InvalidIdentifierError:
        return None
    if node.type is NodeType.DECISION:
        refs.add(node.key)
    elif node.type not in _ATTRIBUTABLE:
        return None  # interpretive: no attribution of its own, so not disclosable
    return refs


async def shared_neighbors(
    graph: GraphStore,
    corpus: CorpusRepository,
    key: str,
    direction: Direction,
    limit: int = 100,
) -> list[Neighbor]:
    """Neighbors of ``key`` whose every corpus reference the shared corpus may disclose."""
    node = await graph.get_node(key)
    if node is None:
        return []
    own = _references(node, ())
    found = [
        (n, _references(n.node, n.provenance.evidence_ids))
        for n in await graph.neighbors(key, direction, limit=limit)
    ]
    wanted = set(own or ()).union(*(refs for _, refs in found if refs))
    versions = {r for r in wanted if "@" in r}  # document ids never contain "@"
    shared = await corpus.shared_references(versions, wanted - versions)
    if own is None or not own <= shared:
        return []
    return [_keyed(n) for n, refs in found if refs is not None and refs <= shared]


_SHARED_AUTHORITIES = frozenset(
    {NodeType.DECISION, NodeType.REGULATION, NodeType.STATUTE, NodeType.UNRESOLVED_AUTHORITY}
)
_ATTRIBUTABLE = _SHARED_AUTHORITIES | {NodeType.PARAGRAPH}


def _keyed(neighbor: Neighbor) -> Neighbor:
    if neighbor.node.type not in _SHARED_AUTHORITIES:
        return neighbor
    return replace(neighbor, node=neighbor.node.model_copy(update={"label": neighbor.node.key}))
