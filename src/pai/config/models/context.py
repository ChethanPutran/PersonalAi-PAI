"""Settings for the conversation context given to the planner and reply steps: history window and the rolling
session summary.
"""

from pydantic import BaseModel, Field

from pai.common.enums.llm import LLMRouteName


class SessionSummaryConfig(BaseModel):
    """Rolling per-session summary of the turns older than the live window (design PAI-MEM-008). Off by default."""

    enabled: bool = Field(
        default=False,
        description="Fold the turns older than the last 10 messages of a chat into a short, guard-checked summary that goes into the prompts. Costs one small model call per fold, in the background, billed to the chat's user.",
    )
    trigger_tokens: int = Field(
        default=1500, ge=100, description="Fold when this many tokens of older turns are not summarized yet."
    )
    trigger_messages: int = Field(
        default=12, ge=2, description="...or when this many older messages are not summarized yet."
    )
    max_tokens: int = Field(default=400, ge=100, le=2000, description="Longest summary, in tokens.")
    route: LLMRouteName | None = Field(
        default=None,
        description="Deprecated: the summary uses llm_routes.chat_summary (point that route at a local model if conversations must not leave the machine). A value here names another route to use instead.",
    )
    input_max_chars: int = Field(
        default=24000, ge=1000, description="Most text of old turns sent to the model in one fold."
    )


class ContextConfig(BaseModel):
    max_history: int = Field(default=10)
    summary: SessionSummaryConfig = Field(default_factory=SessionSummaryConfig)
