"""Optional slow decision layer powered by Strands Agents and Amazon Bedrock."""

import asyncio
import json
from typing import Literal

from botocore.config import Config
from pydantic import BaseModel, Field
from strands import Agent
from strands.models import BedrockModel


class Choice(BaseModel):
    goal: Literal["zone", "repair", "focus", "supply", "free"]
    reason: str = Field(min_length=1, max_length=100, description="一句简短的中文理由")


class BedrockBrain:
    def __init__(self, model_id: str, region: str):
        self.model_id, self.region = model_id, region
        self.model: BedrockModel | None = None

    async def choose(
        self, state: dict, options: dict, event_kinds: list[str]
    ) -> tuple[str, str, dict]:
        if self.model is None:
            # Credential discovery may perform blocking I/O.
            self.model = await asyncio.to_thread(
                BedrockModel,
                model_id=self.model_id,
                region_name=self.region,
                max_tokens=512,
                boto_client_config=Config(
                    connect_timeout=3, read_timeout=6, retries={"total_max_attempts": 1}
                ),
            )
        # Each request gets a fresh conversation so prior battles never accumulate in the prompt.
        agent = Agent(
            model=self.model,
            callback_handler=None,
            system_prompt=(
                "你是 Rift Mecha 游戏的小队指挥官。要让小队在大逃杀中尽可能晚出局。"
                "只从 available_goals 选择当前目标。程序会检查状态并执行指令。"
            ),
        )
        prompt = json.dumps(
            {
                "state": state,
                "available_goals": {
                    name: description for name, (description, _) in options.items()
                },
                "recent_events": event_kinds,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        result = await agent.invoke_async(prompt, structured_output_model=Choice)
        choice = result.structured_output
        if not isinstance(choice, Choice) or choice.goal not in options:
            raise ValueError("Bedrock 返回了当前不可用的目标")
        usage = result.metrics.accumulated_usage
        return (
            choice.goal,
            choice.reason,
            {"input": usage["inputTokens"], "output": usage["outputTokens"]},
        )
