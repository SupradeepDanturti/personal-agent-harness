from dataclasses import dataclass
from typing import Any, Callable


@dataclass
class AgentCapabilities:
    remember: Callable[[str], Any] | None = None
    schedule: Callable[[str, str, int | None], Any] | None = None
    operate: Callable[[str, str], Any] | None = None
    on_usage: Callable[[int, int], Any] | None = None
    on_usage_details: Callable[[dict], Any] | None = None
    max_turns: int = 6
    read_only: bool = False
    web_search: bool = False
    on_evidence: Callable[[list[str]], Any] | None = None
    react_to_message: Callable[[str], Any] | None = None
    research_stage: str | None = None
    dashboard: Callable | None = None
    prompt_mode: str = "main"
    timezone: str | None = None
    home: Any = None
    goals: Any = None
    skills_catalog: Any = None
    connectors_catalog: Any = None
    handoff: dict[str, Any] | None = None

    @property
    def timeout(self):
        return 300 if self.research_stage else 180
