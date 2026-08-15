"""Flux d'orchestration et gestion d'état (LangGraph).

Le graphe est le classique boucle-agent : appeler le modèle, exécuter les outils
qu'il demande, recommencer — jusqu'à ce qu'il n'y ait plus d'outil à appeler, ou
qu'un garde-fou de coût coupe l'exécution.

    START → call_model ─┬─(tool_use)→ execute_tools ─┐
                        │                            │
                        └─(fin / plafond)→ finalize  │
                                              ↓      │
                                             END  ←──┘
"""
from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph

import config
from agent.llm import LLM


class AgentState(TypedDict):
    """État partagé entre les nœuds du graphe."""

    # Historique complet de la conversation (format Messages API).
    messages: Annotated[list[dict[str, Any]], operator.add]
    # Nombre d'appels modèle effectués dans cette exécution.
    turns: int
    # Raison d'arrêt anticipé : "max_turns", "budget", ou None.
    halted: str | None


def build_graph(llm: LLM):
    """Construit et compile le graphe d'exécution de l'agent."""

    async def call_model(state: AgentState) -> dict[str, Any]:
        # Garde-fou 1 : plafond de tours par exécution.
        if state["turns"] >= config.MAX_TURNS:
            llm.guard.log("halted", reason="max_turns", turns=state["turns"])
            return {"halted": "max_turns"}

        # Garde-fou 2 : plafond de dépense sur la session.
        if llm.over_budget():
            llm.guard.log("halted", reason="budget", cost_usd=llm.usage.cost_usd)
            return {"halted": "budget"}

        response = await llm.call_model(state["messages"])
        # On réinjecte `content` tel quel : les blocs de réflexion doivent être
        # rendus au modèle sans modification au tour suivant.
        return {
            "messages": [{"role": "assistant", "content": response.content}],
            "turns": state["turns"] + 1,
        }

    async def execute_tools(state: AgentState) -> dict[str, Any]:
        last = state["messages"][-1]
        results = await llm.execute_tools(last["content"])
        if not results:
            return {}
        return {"messages": [{"role": "user", "content": results}]}

    async def finalize(state: AgentState) -> dict[str, Any]:
        """Referme un éventuel tool_use resté sans réponse.

        L'API refuse un historique où un bloc tool_use n'est pas suivi de son
        tool_result ; sans ce filet, une exécution coupée casserait la requête
        suivante.
        """
        last = state["messages"][-1]
        if last["role"] != "assistant":
            return {}
        pending = tool_calls_of_content(last["content"])
        if not pending:
            return {}
        reason = {
            "max_turns": f"plafond de {config.MAX_TURNS} tours atteint",
            "budget": f"plafond de budget de ${config.BUDGET_USD:.2f} atteint",
        }.get(state.get("halted") or "", "exécution interrompue")
        return {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": f"Non exécuté : {reason}.",
                            "is_error": True,
                        }
                        for block in pending
                    ],
                }
            ]
        }

    def route(state: AgentState) -> Literal["execute_tools", "finalize"]:
        if state.get("halted"):
            return "finalize"
        last = state["messages"][-1]
        if last["role"] == "assistant" and tool_calls_of_content(last["content"]):
            return "execute_tools"
        return "finalize"

    builder = StateGraph(AgentState)
    builder.add_node("call_model", call_model)
    builder.add_node("execute_tools", execute_tools)
    builder.add_node("finalize", finalize)

    builder.add_edge(START, "call_model")
    builder.add_conditional_edges("call_model", route, ["execute_tools", "finalize"])
    builder.add_edge("execute_tools", "call_model")
    builder.add_edge("finalize", END)

    return builder.compile()


def tool_calls_of_content(content: Any) -> list[Any]:
    """Blocs tool_use d'un contenu de message (objets SDK ou dicts)."""
    if not isinstance(content, list):
        return []
    calls = []
    for block in content:
        kind = block.get("type") if isinstance(block, dict) else getattr(block, "type", None)
        if kind == "tool_use":
            calls.append(block)
    return calls


# Limite de récursion LangGraph : 2 nœuds par tour, plus la marge de sortie.
RECURSION_LIMIT = config.MAX_TURNS * 2 + 10
