# covers: backend/agents/prompts.py
"""What an agent's stringency level adds to its system prompt."""

from unittest.mock import MagicMock

from backend.agents.config import AgentConfig, AgentsSettings, MCPIntegration
from backend.agents.mcp_loader import MCPLoader
from backend.agents.prompts import STRINGENCY_GUIDANCE
from backend.agents.tests.conftest import MockNode
from backend.agents.worker import AgentWorker, EventItem
from backend.core import GraphStorage
from backend.core.system_node_rules import STRINGENCY_LEVELS
from backend.service import GraphService


def _graph_loader():
    """A loader with the built-in GRAPH tools, connected without a server."""
    graph = MCPIntegration(id="GRAPH", name="Graph", url="http://127.0.0.1:9/mcp")
    loader = MCPLoader([graph])
    loader.connect(graph)
    return loader


def test_stringency_changes_the_prompt_and_nothing_else():
    """No level leaves the prompt as it was; no level changes the tools offered."""
    assert set(STRINGENCY_GUIDANCE) == set(STRINGENCY_LEVELS)
    prompts, tools = {}, {}
    for level in (None, *STRINGENCY_LEVELS):
        metadata = {
            "prompts": {"task_prompt": "Tidy up"},
            "mcp_integration_ids": ["GRAPH"],
            **({"stringency": level} if level else {}),
        }
        worker = AgentWorker(
            config=AgentConfig.from_node(
                MockNode("a", "A", "Agent", metadata=metadata)
            ),
            settings=AgentsSettings(enabled=True),
            mcp_loader=_graph_loader(),
            graph_service=None,
            on_result=lambda result: None,
        )
        worker._llm_client = MagicMock()
        worker._llm_client.execute_with_tools.return_value = {
            "success": True,
            "trace": [],
            "final_response": "ok",
        }
        worker._process_event(EventItem("event-1", {"event_type": "node.create"}))
        call = worker._llm_client.execute_with_tools.call_args.kwargs
        prompts[level], tools[level] = call["system_prompt"], call["tools"]

    plain = prompts.pop(None)
    for level, prompt in prompts.items():
        section = (
            f"\n\n--- CONVENTIONS ---\n{STRINGENCY_GUIDANCE[level]}"
            "\n--- END CONVENTIONS ---"
        )
        assert prompt.replace(section, "") == plain != prompt
    assert tools[None]
    assert all(offered == tools[None] for offered in tools.values())


def test_a_background_agent_can_read_type_conventions(tmp_path):
    """The guidance points at get_type_conventions, so the tool must run."""

    service = GraphService(GraphStorage(str(tmp_path / "graph.json")))
    loader = _graph_loader()
    execute = loader.create_tool_executor(graph_service=service, agent_id="a")
    result = execute("GRAPH__get_type_conventions", {"node_type": "Actor"})
    assert [t["node_type"] for t in result["node_types"]] == ["Actor"]
