"""Agents and the workflows that compose them (research, brief verification).

Agents reason; deterministic code in ``verification`` decides whether what they cite exists,
is in scope and is quoted accurately; humans approve at the gate.
"""

from lexgraph.agents.assertion import assertion_workflow
from lexgraph.agents.brief import brief_workflow
from lexgraph.agents.ontology import ontology_workflow
from lexgraph.agents.orchestration import orchestrated_research_workflow
from lexgraph.agents.research import AgentServices
from lexgraph.agents.summary import summary_workflow
from lexgraph.policy.classification import ClassificationPolicy
from lexgraph.workflows.model import WorkflowDefinition


def workflow_definitions(
    services: AgentServices, policy: ClassificationPolicy
) -> dict[str, WorkflowDefinition]:
    definitions = [
        orchestrated_research_workflow(services),  # research v2; v1 runs still resume
        brief_workflow(services, policy),
        ontology_workflow(services),
        assertion_workflow(services),
        summary_workflow(services),
    ]
    return {d.workflow_type: d for d in definitions}
