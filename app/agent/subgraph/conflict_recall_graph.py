from app.agent.prompt.conflict_recall_prompt import CONFLICT_RECALL_PROMPT
from app.agent.subgraph.recall_context import RecallGraph


class ConflictRecallGraph(RecallGraph):
    purpose = "conflict"
    prompt = CONFLICT_RECALL_PROMPT
