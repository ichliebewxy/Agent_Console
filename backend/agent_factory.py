"""Assemble the supervisor tools and middleware and publish the same catalog to the planner."""

import plan_execute
from agent_prompt import SYSTEM_PROMPT
from context_compaction import ToolResultCompactionMiddleware
from core_tools import REVIEW_TOOLS, TOOLS
from goal_mode import AgentCycleLimitMiddleware
from runtime_context import active_workspace_dir
from subagents import build_subagent_tools


def build_main_agent(model, *, create_agent, instrument_tools):
    """Discover runtime integrations on each initialization or configuration refresh."""
    from mcp_service import get_discovered_mcp_tools
    from search_tool import search_knowledge_base
    from skill_service import SKILL_TOOLS

    mcp_tools = get_discovered_mcp_tools()
    runtime_tools = [
        search_knowledge_base,
        *TOOLS,
        *REVIEW_TOOLS,
        *SKILL_TOOLS,
        *build_subagent_tools(model),
        *mcp_tools,
    ]
    worker = create_agent(
        model=model,
        tools=instrument_tools(runtime_tools),
        middleware=[
            ToolResultCompactionMiddleware(
                lambda: active_workspace_dir() / ".context_tool_results",
                display_root=".context_tool_results",
            ),
            AgentCycleLimitMiddleware(),
        ],
        system_prompt=(
            SYSTEM_PROMPT
            + "\nTreat a knowledge tool's abstained or unavailable status as a lack "
            "of evidence. Never fill the missing facts from memory or speculation."
        ),
        name="main_agent",
    )
    plan_execute.set_runtime_tools(runtime_tools)
    print(
        "LangChain 主 Agent 初始化完成；固定工具：知识库、"
        "bash/read_file/write_file/edit_file/glob、review、Skills/Subagent；"
        f"启动发现 MCP({len(mcp_tools)})。"
    )
    return worker
