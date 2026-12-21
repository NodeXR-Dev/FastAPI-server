from app.agent.prompt.rationale_recall_prompt import RATIONALE_RECALL_PROMPT
from app.agent.subgraph.recall_context import RecallGraph


class RationaleRecallGraph(RecallGraph):
    purpose = "rationale"
    prompt = RATIONALE_RECALL_PROMPT
