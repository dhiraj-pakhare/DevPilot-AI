from typing import Any, Callable

from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session, sessionmaker

from app.agents.nodes.code_reviewer import make_code_reviewer_node
from app.agents.nodes.debugger_agent import make_debugger_agent_node
from app.agents.nodes.developer_agent import make_developer_agent_node
from app.agents.nodes.issue_understanding import make_issue_understanding_node
from app.agents.nodes.planning_agent import make_planning_agent_node
from app.agents.nodes.repository_analyzer import make_repository_analyzer_node
from app.agents.nodes.test_runner import make_test_runner_node
from app.agents.routers.planning_routers import (
    route_after_analysis,
    route_after_debugger,
    route_after_developer,
    route_after_issue_understanding,
    route_after_planning,
    route_after_review,
    route_after_test_runner,
)
from app.config import Settings
from app.database.models import Repository
from app.models.agents import WorkflowState
from app.models.llm import LLMProvider
from app.models.retrieval import SearchRequest
from app.sandbox.docker_runner import DockerRunnerProtocol
from app.services.indexing_service import search_repository


def build_planning_graph(
    session_factory: sessionmaker[Session],
    llm_provider: LLMProvider,
    settings: Settings,
    search_fn: Callable[[Session, Repository, SearchRequest, Settings], Any] = search_repository,
    max_schema_retries: int = 1,
    include_developer: bool = False,
    include_test_runner: bool = False,
    include_debug_review: bool = False,
    docker_runner: DockerRunnerProtocol | None = None,
):
    """Build and compile the controlled LangGraph workflow.

    Full Phase 8 topology (include_developer=True, include_test_runner=True, include_debug_review=True):
        START -> repository_analyzer -> issue_understanding -> planning_agent
              -> developer_agent -> test_runner -> (conditional)
                 -> debugger_agent -> (conditional) -> developer_agent | code_reviewer
                 -> code_reviewer -> (conditional) -> developer_agent | END
    """
    graph = StateGraph(WorkflowState)

    graph.add_node(
        "repository_analyzer",
        make_repository_analyzer_node(
            session_factory=session_factory,
            settings=settings,
            search_fn=search_fn,
        ),
    )
    graph.add_node(
        "issue_understanding",
        make_issue_understanding_node(
            llm_provider=llm_provider,
            max_schema_retries=max_schema_retries,
        ),
    )
    graph.add_node(
        "planning_agent",
        make_planning_agent_node(
            llm_provider=llm_provider,
            max_schema_retries=max_schema_retries,
        ),
    )

    graph.add_edge(START, "repository_analyzer")
    graph.add_conditional_edges(
        "repository_analyzer",
        route_after_analysis,
        {
            "issue_understanding": "issue_understanding",
            "end": END,
        },
    )
    graph.add_conditional_edges(
        "issue_understanding",
        route_after_issue_understanding,
        {
            "planning_agent": "planning_agent",
            "end": END,
        },
    )

    if include_developer:
        graph.add_node(
            "developer_agent",
            make_developer_agent_node(
                session_factory=session_factory,
                llm_provider=llm_provider,
                settings=settings,
                max_schema_retries=max_schema_retries,
            ),
        )
        graph.add_conditional_edges(
            "planning_agent",
            route_after_planning,
            {
                "developer_agent": "developer_agent",
                "end": END,
            },
        )
        if include_test_runner:
            graph.add_node(
                "test_runner",
                make_test_runner_node(
                    session_factory=session_factory,
                    settings=settings,
                    runner=docker_runner,
                ),
            )
            graph.add_conditional_edges(
                "developer_agent",
                route_after_developer,
                {
                    "test_runner": "test_runner",
                    "end": END,
                },
            )
            if include_debug_review:
                graph.add_node(
                    "debugger_agent",
                    make_debugger_agent_node(
                        session_factory=session_factory,
                        llm_provider=llm_provider,
                        settings=settings,
                        max_schema_retries=max_schema_retries,
                    ),
                )
                graph.add_node(
                    "code_reviewer",
                    make_code_reviewer_node(
                        session_factory=session_factory,
                        llm_provider=llm_provider,
                        max_schema_retries=max_schema_retries,
                    ),
                )
                graph.add_conditional_edges(
                    "test_runner",
                    route_after_test_runner,
                    {
                        "code_reviewer": "code_reviewer",
                        "debugger_agent": "debugger_agent",
                    },
                )
                graph.add_conditional_edges(
                    "debugger_agent",
                    route_after_debugger,
                    {
                        "developer_agent": "developer_agent",
                        "code_reviewer": "code_reviewer",
                    },
                )
                graph.add_conditional_edges(
                    "code_reviewer",
                    route_after_review,
                    {
                        "developer_agent": "developer_agent",
                        "end": END,
                    },
                )
            else:
                graph.add_edge("test_runner", END)
        else:
            graph.add_edge("developer_agent", END)
    else:
        graph.add_edge("planning_agent", END)

    return graph.compile()
