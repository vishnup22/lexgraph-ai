"""Agents and the workflows that compose them (research, brief verification).

Agents reason; deterministic code in ``verification`` decides whether what they cite exists,
is in scope and is quoted accurately; humans approve at the gate.
"""

from lexgraph.agents.brief import brief_workflow
from lexgraph.agents.ontology import ontology_workflow
from lexgraph.agents.research import AgentServices, research_workflow
from lexgraph.policy.classification import ClassificationPolicy
from lexgraph.workflows.model import WorkflowDefinition


def workflow_definitions(
    services: AgentServices, policy: ClassificationPolicy
) -> dict[str, WorkflowDefinition]:
    definitions = [
        research_workflow(services),
        brief_workflow(services, policy),
        ontology_workflow(services),
    ]
    return {d.workflow_type: d for d in definitions}
