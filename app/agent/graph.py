"""
LangGraph 编排：
  context -> flow ─命定话术─> END
                 └─否则─> intent -> router ┬-> rag      -> answer
                                            ├-> tools    -> answer
                                            ├-> smalltalk (问候/致谢/澄清，不建单)
                                            └-> fallback  (转人工/投诉/多轮未解决 -> 建工单)
rag 检索为空时：本轮走 smalltalk 的澄清话术，连续多轮无结果才转 fallback。
flow 是运营在「配置中心」配的问答流，命中关键词即按固定话术作答（可多步）。
"""
from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from app.agent.nodes.answer import answer_node
from app.agent.nodes.context import context_node
from app.agent.nodes.fallback import fallback_node
from app.agent.nodes.flow import flow_node, route_after_flow
from app.agent.nodes.intent import intent_node
from app.agent.nodes.rag import rag_node, route_after_rag
from app.agent.nodes.router import route_after_router, router_node
from app.agent.nodes.smalltalk import smalltalk_node
from app.agent.nodes.tools_node import tools_node
from app.agent.state import ChatState

builder = StateGraph(ChatState)
builder.add_node("context", context_node)
builder.add_node("flow", flow_node)
builder.add_node("intent", intent_node)
builder.add_node("router", router_node)
builder.add_node("rag", rag_node)
builder.add_node("tools", tools_node)
builder.add_node("answer", answer_node)
builder.add_node("smalltalk", smalltalk_node)
builder.add_node("fallback", fallback_node)

builder.add_edge(START, "context")
builder.add_edge("context", "flow")
builder.add_conditional_edges("flow", route_after_flow, {"flow_end": END, "intent": "intent"})
builder.add_edge("intent", "router")
builder.add_conditional_edges("router", route_after_router,
                              {"rag": "rag", "tools": "tools", "smalltalk": "smalltalk",
                               "clarify": "smalltalk", "fallback": "fallback"})
builder.add_conditional_edges("rag", route_after_rag,
                              {"answer": "answer", "smalltalk": "smalltalk", "fallback": "fallback"})
builder.add_edge("tools", "answer")
builder.add_edge("answer", END)
builder.add_edge("smalltalk", END)
builder.add_edge("fallback", END)

graph = builder.compile()
