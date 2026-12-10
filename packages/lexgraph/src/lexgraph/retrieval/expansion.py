"""Citation-network expansion: find paragraphs that cite the same authorities as the seeds.

For each seed paragraph, follow CITES to its authorities, then follow CITES backwards to
other paragraphs citing those authorities. Candidates are ranked by how many distinct
authorities they share with the seeds (ties by paragraph id).
"""

from collections import Counter
from collections.abc import Sequence

from lexgraph.ontology.schema import RelationType
from lexgraph.ontology.store import Direction, GraphStore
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
