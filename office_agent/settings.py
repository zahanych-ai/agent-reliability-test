"""All settings in one place. Each can be set as an environment variable with the prefix OFFICE_AGENT_."""

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

Effort = Literal["low", "medium", "high", "xhigh", "max"]
BENCHMARK = Path(__file__).resolve().parents[2] / "public" / "automationbench" / "code-1.5.0.1"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OFFICE_AGENT_", frozen=True, extra="forbid")

    model: str = Field("claude-sonnet-5-6", description="Claude model of the agent")
    effort: Effort = Field("medium", description="how much the agent thinks")
    control: bool = Field(True, description="the control layer; off = the bare agent")
    max_steps: int = Field(50, gt=0, description="most answers of the agent for one task, the benchmark's own limit")
    max_tokens: int = Field(64_000, gt=0, description="longest single answer of the agent, the benchmark's own value")
    max_usd: float = Field(3.0, gt=0, description="cost limit for one task; no new call is made once it is reached")

    check_model: str = Field("", description="model of the control layer; empty = the same as the agent")
    check_effort: Effort = Field("medium", description="how much the control layer thinks")
    check_max_tokens: int = Field(16_000, gt=0, description="longest single answer of the control layer")
    returns_before_hold: int = Field(3, ge=0, description="how often changes to one address are sent back before the next one is held for a person")
    evidence_chars: int = Field(60_000, gt=0, description="longest piece of one app answer that the control layer reads")

    base_url: str = Field("http://127.0.0.1:18790", description="address of the Claude API or of a gateway in front of it")
    tries: int = Field(8, gt=0, description="tries for one call when the API is busy or fails (429, 5xx, broken connection)")
    longest_wait: float = Field(60, ge=0, description="longest pause in seconds between two tries")
    timeout: float = Field(900, gt=0, description="seconds before a silent connection is given up")

    benchmark: Path = Field(BENCHMARK, description="folder of the AutomationBench code: simulated apps and grader")
