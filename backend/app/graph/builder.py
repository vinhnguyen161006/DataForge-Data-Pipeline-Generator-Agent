from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.graph import nodes, optimize_nodes, release_nodes
from app.graph.context import GraphContext
from app.graph.state import PipelineState

PipelineGraph = CompiledStateGraph[PipelineState, GraphContext, PipelineState, PipelineState]


def build_graph(checkpointer: BaseCheckpointSaver[str]) -> PipelineGraph:
    graph: StateGraph[PipelineState, GraphContext, PipelineState, PipelineState] = StateGraph(
        PipelineState, context_schema=GraphContext
    )

    graph.add_node("profile", nodes.profile_node)
    graph.add_node("modeler", nodes.modeler_node)
    graph.add_node("clarify", nodes.clarify_node)
    graph.add_node("design_gate", nodes.design_gate_node)
    graph.add_node("codegen", nodes.codegen_node)
    graph.add_node("execute", nodes.execute_node)
    graph.add_node("optimize", optimize_nodes.optimize_node)
    graph.add_node("benchmark", optimize_nodes.benchmark_node)
    graph.add_node("code_gate", release_nodes.code_gate_node)
    graph.add_node("publish", release_nodes.publish_node)
    graph.add_node("dashboard", release_nodes.dashboard_node)

    graph.add_edge(START, "profile")
    graph.add_conditional_edges("profile", nodes.route_after_profile)
    graph.add_conditional_edges("modeler", nodes.route_after_modeler)
    graph.add_edge("clarify", "modeler")
    graph.add_conditional_edges("design_gate", nodes.route_after_design_gate)
    graph.add_conditional_edges("codegen", nodes.route_after_codegen)
    graph.add_conditional_edges("execute", nodes.route_after_execute)
    graph.add_edge("optimize", "benchmark")
    graph.add_conditional_edges("benchmark", optimize_nodes.route_after_benchmark)
    graph.add_conditional_edges("code_gate", release_nodes.route_after_code_gate)
    graph.add_conditional_edges("publish", release_nodes.route_after_publish)
    graph.add_edge("dashboard", END)

    return graph.compile(checkpointer=checkpointer)
