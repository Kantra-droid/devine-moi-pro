"""Point d'entrée : boucle en ligne de commande.

Usage :  python main.py
"""
from __future__ import annotations

import asyncio
import os
import sys

import config
from agent.graph import RECURSION_LIMIT, build_graph
from agent.llm import LLM, text_of
from safety.guard import Guard
from tools.files import FilesystemTools

BANNER = """
╭──────────────────────────────────────────────────────────────╮
│  Agent unifié — Sprint 1 (fichiers + commandes système)       │
╰──────────────────────────────────────────────────────────────╯
  Dossier de travail : {workspace}
  Modèle             : {model} (effort : {effort})
  Garde-fous         : {max_turns} tours max/exécution, budget ${budget:.2f}
  Journal            : {journal}

  Tape ta demande en langage naturel.
  Commandes : /aide  /coût  /reset  /quitter
"""

HELP = """
  /aide      cette aide
  /coût      consommation en tokens et coût cumulés de la session
  /reset     repart d'une conversation vierge (garde le compteur de coût)
  /quitter   quitte l'agent  (Ctrl-D fait pareil)
"""


async def run_once(graph, llm, history: list[dict]) -> list[dict]:
    """Exécute un tour complet et affiche la réponse. Retourne l'historique à jour."""
    before = llm.usage.snapshot()

    final_state = await graph.ainvoke(
        {"messages": history, "turns": 0, "halted": None},
        config={"recursion_limit": RECURSION_LIMIT},
    )

    # Dernière réponse assistante du run.
    answer = ""
    for message in reversed(final_state["messages"]):
        if message["role"] == "assistant":
            answer = text_of_message(message)
            if answer:
                break

    print(f"\n{answer or '(pas de réponse textuelle)'}")

    halted = final_state.get("halted")
    if halted == "max_turns":
        print(
            f"\n  ⏹  Arrêt : plafond de {config.MAX_TURNS} tours atteint. "
            f"Relance avec une demande plus précise pour continuer."
        )
    elif halted == "budget":
        print(
            f"\n  ⏹  Arrêt : plafond de budget de ${config.BUDGET_USD:.2f} atteint."
        )

    spent = llm.usage.since(before)
    print(
        f"\n  ── {final_state['turns']} tour(s), {spent.model_calls} appel(s) modèle"
        f" — {spent.format()}"
        f"  |  session : {llm.usage.format()}"
    )
    return final_state["messages"]


def text_of_message(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    chunks = []
    for block in content:
        kind = block.get("type") if isinstance(block, dict) else getattr(block, "type", None)
        if kind == "text":
            chunks.append(block["text"] if isinstance(block, dict) else block.text)
    return "\n".join(chunks).strip()


async def main() -> int:
    if not (os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")):
        print(
            "Erreur : aucune clé API trouvée.\n"
            "Copie .env.example vers .env et renseigne ANTHROPIC_API_KEY.",
            file=sys.stderr,
        )
        return 1

    guard = Guard()
    print(
        BANNER.format(
            workspace=guard.workspace,
            model=config.MODEL,
            effort=config.EFFORT,
            max_turns=config.MAX_TURNS,
            budget=config.BUDGET_USD,
            journal=guard.journal_path,
        )
    )

    async with FilesystemTools(guard) as files:
        llm = LLM(guard, files)
        graph = build_graph(llm)
        history: list[dict] = []
        guard.log("session_start", workspace=str(guard.workspace), model=config.MODEL)

        while True:
            try:
                user_input = (await asyncio.to_thread(input, "\n› ")).strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break

            if not user_input:
                continue
            command = user_input.lower()
            if command in {"/quitter", "/quit", "/exit"}:
                break
            if command == "/aide":
                print(HELP)
                continue
            if command in {"/coût", "/cout"}:
                print(f"\n  Session : {llm.usage.format()}"
                      f" sur {llm.usage.model_calls} appel(s) modèle.")
                continue
            if command == "/reset":
                history = []
                print("\n  Conversation réinitialisée.")
                continue

            history = history + [{"role": "user", "content": user_input}]
            try:
                history = await run_once(graph, llm, history)
            except KeyboardInterrupt:
                print("\n  Interrompu.")
                history = history[:-1]
            except Exception as exc:  # noqa: BLE001 — la CLI ne doit jamais mourir
                guard.log("error", error=str(exc), type=type(exc).__name__)
                print(f"\n  ✖ Erreur : {exc}")
                history = history[:-1]

    guard.log("session_end", cost_usd=round(llm.usage.cost_usd, 6),
              model_calls=llm.usage.model_calls)
    print(f"\nSession terminée — {llm.usage.format()}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
