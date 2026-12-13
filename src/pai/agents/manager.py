"""Coordinates the stub agents: creates them, starts and stops them, and routes a goal to one by keyword."""

from typing import Any

from loguru import logger

from pai.agents.base import BaseAgent
from pai.agents.conversation import ConversationAgent
from pai.agents.productivity import ProductivityAgent
from pai.common.manager import Manager
from pai.event_bus.bus import EventBus


class AgentManager(Manager):
    """Manages lifecycle, coordination, and goal routing for all agents."""

    name = "agent_manager"

    def __init__(self, event_bus: EventBus) -> None:
        super().__init__(event_bus=event_bus)
        self._agents: dict[str, BaseAgent] = {}
        self._agent_capabilities: dict[str, str] = {}  # capability -> agent_name

    async def _on_initialize(self) -> None:
        # Instantiate all agents
        agent_classes = [ConversationAgent, ProductivityAgent]
        for cls in agent_classes:
            agent = cls()
            await agent.initialize()
            self._agents[agent.name] = agent
            for cap in agent.get_capabilities():
                self._agent_capabilities[cap] = agent.name
        logger.info(f"AgentManager initialized with {len(self._agents)} agents")

    async def start(self) -> None:
        for agent in self._agents.values():
            await agent.start()
        logger.info("All agents started")

    async def _on_shutdown(self) -> None:
        await self.stop()
        logger.info("All agents shut down")

    async def stop(self) -> None:
        for agent in self._agents.values():
            await agent.stop()

    async def send_goal(self, agent_name: str, goal: str, context: dict[str, Any]) -> dict[str, Any]:
        agent = self._agents.get(agent_name)
        if not agent:
            raise ValueError(f"Agent '{agent_name}' not found")
        return await agent.process_goal(goal, context)

    async def route_goal(self, goal: str, context: dict[str, Any]) -> dict[str, Any]:
        """Automatically select the best agent for a goal."""
        goal_lower = goal.lower()
        if any(word in goal_lower for word in ["travel", "flight", "hotel", "taxi", "transport"]):
            agent_name = "travel_agent"
        elif any(word in goal_lower for word in ["health", "exercise", "workout", "fitness", "steps"]):
            agent_name = "health_agent"
        elif any(word in goal_lower for word in ["code", "debug", "program", "function"]):
            agent_name = "coding_agent"
        elif any(word in goal_lower for word in ["finance", "budget", "expense", "money"]):
            agent_name = "finance_agent"
        elif any(word in goal_lower for word in ["automate", "workflow", "script"]):
            agent_name = "automation_agent"
        elif any(word in goal_lower for word in ["schedule", "todo", "remind", "task"]):
            agent_name = "productivity_agent"
        elif any(word in goal_lower for word in ["translate", "summarize", "conversation"]):
            agent_name = "communication_agent"
        else:
            agent_name = "research_agent"  # default
        return await self.send_goal(agent_name, goal, context)

    async def handle_agent_event(self, event_type: str, data: dict[str, Any]) -> None:
        for agent in self._agents.values():
            await agent.handle_event(event_type, data)

    async def get_agent_status(self, agent_name: str | None = None) -> dict[str, Any]:
        if agent_name:
            agent = self._agents.get(agent_name)
            return {agent_name: {"running": agent._running if agent else False}}
        return {name: {"running": agent._running} for name, agent in self._agents.items()}
