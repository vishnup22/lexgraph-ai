"""Graph reads: citation-network expansion and the disclosure-checked neighbor view.

Expansion: for each seed paragraph, follow CITES to its authorities, then follow CITES
backwards to other paragraphs citing those authorities. Candidates are ranked by how many
distinct authorities they share with the seeds (ties by paragraph id). Expansion returns
paragraph ids only; their text is loaded through the snapshot join, which serves PUBLIC
versions only.

Both reads page through the graph and filter each page before counting it towards the
limit (``admitted_neighbors``), so entries the caller may not use (other snapshots,
non-PUBLIC or filtered-out documents) cannot take up the candidate budget. Paging stops
after ``max_pages``; the caller is told when a scan stopped there.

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
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from functools import partial

from lexgraph.common.errors import InvalidIdentifierError
from lexgraph.common.ids import parse_evidence_id
from lexgraph.ontology.schema import Node, NodeType, RelationType
from lexgraph.ontology.store import Direction, GraphStore, Neighbor
from lexgraph.persistence.corpus import CorpusRepository
from lexgraph.retrieval.types import Hit, RetrievalMethod, SearchCoverage

# Keeps the neighbors of one page that the caller may use, in page order.
Admit = Callable[[list[Neighbor]], Awaitable[list[Neighbor]]]
# Reads one page of neighbors: (limit, offset) -> neighbors in a stable order.
Page = Callable[[int, int], Awaitable[list[Neighbor]]]
MAX_PAGES = 10


async def admitted_neighbors(page: Page, admit: Admit, want: int) -> tuple[list[Neighbor], bool]:
    """Up to ``want`` admitted neighbors, paging so that rejected ones never use the budget.
    Returns them and whether the scan stopped at ``MAX_PAGES`` with pages left unread."""
    kept: list[Neighbor] = []
    for n in range(MAX_PAGES):
        batch = await page(want, n * want)
        kept.extend(await admit(batch))
        if len(kept) >= want or len(batch) < want:
            return kept[:want], False
    return kept, True


async def co_citation_expansion(
    graph: GraphStore,
    seed_paragraph_ids: Sequence[str],
    admit: Admit,
    *,
    k: int,
    coverage: SearchCoverage,
) -> list[Hit]:
    """Paragraphs sharing cited authorities with the seeds; ``admit`` keeps paragraphs the
    search may return (snapshot, PUBLIC, filters), checked before the per-authority limit."""
    max_authorities, max_citing_per_authority = 25, 50
    seeds = set(seed_paragraph_ids)
    authorities: list[str] = []
    for paragraph_id in seed_paragraph_ids:
        cited = await graph.neighbors(paragraph_id, Direction.OUT, [RelationType.CITES])
        authorities.extend(n.node.key for n in cited if n.node.key not in authorities)
    shared: Counter[str] = Counter()
    for authority in authorities[:max_authorities]:
        citing, limited = await admitted_neighbors(
            partial(graph.neighbors, authority, Direction.IN, [RelationType.CITES]),
            admit,
            max_citing_per_authority,
        )
        coverage.graph_scan_limited |= limited or len(authorities) > max_authorities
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
    """Neighbors of ``key`` whose every corpus reference the shared corpus may disclose.
    Withheld neighbors do not count towards ``limit`` (pages are filtered first)."""
    node = await graph.get_node(key)
    if node is None:
        return []
    own = _references(node, ())
    if own is None or not own <= await _disclosable(corpus, own):
        return []

    async def admit(batch: list[Neighbor]) -> list[Neighbor]:
        found = [(n, _references(n.node, n.provenance.evidence_ids)) for n in batch]
        shared = await _disclosable(corpus, set().union(*(refs for _, refs in found if refs)))
        return [_keyed(n) for n, refs in found if refs is not None and refs <= shared]

    shown, _limited = await admitted_neighbors(
        partial(graph.neighbors, key, direction, None), admit, limit
    )
    return shown


async def _disclosable(corpus: CorpusRepository, refs: set[str]) -> set[str]:
    versions = {r for r in refs if "@" in r}  # document ids never contain "@"
    return await corpus.shared_references(versions, refs - versions)


_SHARED_AUTHORITIES = frozenset(
    {NodeType.DECISION, NodeType.REGULATION, NodeType.STATUTE, NodeType.UNRESOLVED_AUTHORITY}
)
_ATTRIBUTABLE = _SHARED_AUTHORITIES | {NodeType.PARAGRAPH}


def _keyed(neighbor: Neighbor) -> Neighbor:
    if neighbor.node.type not in _SHARED_AUTHORITIES:
        return neighbor
    return replace(neighbor, node=neighbor.node.model_copy(update={"label": neighbor.node.key}))
