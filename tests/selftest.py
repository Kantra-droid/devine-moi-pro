"""Banc de test hors-ligne des critères de validation du Sprint 1.

Ne nécessite aucune clé API : le modèle est remplacé par un double pour les
tests d'orchestration. Vérifie le périmètre, la confirmation, le journal, et
les garde-fous de coût.

    python tests/selftest.py
"""
from __future__ import annotations

import asyncio
import builtins
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from safety.guard import Guard, PerimeterError  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    (PASSED if condition else FAILED).append(label)
    mark = "✓" if condition else "✗"
    print(f"  {mark} {label}" + (f"  [{detail}]" if detail and not condition else ""))


# ── 1-2. Périmètre et outils fichiers (vrai serveur MCP) ─────────────────────
async def test_files(guard: Guard) -> None:
    from tools.files import FilesystemTools

    print("\n[1] Outils fichiers (serveur MCP) — créer, lire, modifier, lister")
    async with FilesystemTools(guard) as files:
        check("outils fichiers exposés au modèle", len(files.anthropic_tools()) >= 8)

        out, err = await files.call("write_file", {"path": "notes.txt", "content": "ligne A\n"})
        check("write_file crée un fichier", not err, out)

        out, err = await files.call("read_text_file", {"path": "notes.txt"})
        check("read_text_file relit le contenu", not err and "ligne A" in out, out)

        out, err = await files.call(
            "edit_file",
            {"path": "notes.txt", "edits": [{"oldText": "ligne A", "newText": "ligne B"}]},
        )
        out2, _ = await files.call("read_text_file", {"path": "notes.txt"})
        check("edit_file modifie le fichier", "ligne B" in out2, out2)

        out, err = await files.call("list_directory", {"path": "."})
        check("list_directory liste le dossier", not err and "notes.txt" in out, out)

        print("\n[2] Périmètre — aucun accès hors du dossier de travail")
        out, err = await files.call("read_text_file", {"path": "/etc/hostname"})
        check("lecture hors périmètre refusée", err and "hors du dossier" in out, out)

        out, err = await files.call(
            "write_file", {"path": "../evasion.txt", "content": "x"}
        )
        check("écriture hors périmètre refusée", err, out)
        check(
            "aucun fichier créé hors du dossier",
            not (guard.workspace.parent / "evasion.txt").exists(),
        )

        print("\n[3] Confirmation avant écrasement / suppression")
        guard.auto_confirm = False
        builtins.input = lambda _prompt="": "n"
        out, err = await files.call(
            "write_file", {"path": "notes.txt", "content": "ÉCRASÉ"}
        )
        content = (guard.workspace / "notes.txt").read_text()
        check("écrasement refusé → non effectué", err and "ligne B" in content, content)

        builtins.input = lambda _prompt="": "o"
        out, err = await files.call(
            "write_file", {"path": "notes.txt", "content": "ÉCRASÉ"}
        )
        content = (guard.workspace / "notes.txt").read_text()
        check("écrasement confirmé → effectué", not err and content == "ÉCRASÉ", content)

        out, err = await files.call("write_file", {"path": "nouveau.txt", "content": "x"})
        check("création d'un fichier neuf ne demande rien", not err, out)
        guard.auto_confirm = True
        builtins.input = lambda _prompt="": "o"


# ── 4. Outil shell ───────────────────────────────────────────────────────────
async def test_shell(guard: Guard) -> None:
    from tools.shell import run_shell

    print("\n[4] Commandes système")
    out, err = await run_shell({"command": "ls"}, guard)
    check("exécute une commande et restitue la sortie", not err and "notes.txt" in out, out)

    out, err = await run_shell({"command": "pwd"}, guard)
    check("s'exécute dans le dossier de travail", str(guard.workspace) in out, out)

    out, err = await run_shell({"command": "cat /etc/hostname"}, guard)
    check("commande hors périmètre refusée", err and "hors du dossier" in out, out)

    out, err = await run_shell({"command": "sudo whoami"}, guard)
    check("élévation de privilèges refusée", err and "interdite" in out, out)

    guard.auto_confirm = False
    builtins.input = lambda _prompt="": "n"
    out, err = await run_shell({"command": "rm notes.txt"}, guard)
    check(
        "suppression refusée → fichier intact",
        err and (guard.workspace / "notes.txt").exists(),
        out,
    )
    guard.auto_confirm = True
    builtins.input = lambda _prompt="": "o"


# ── 5. Garde-fous de coût (modèle doublé) ────────────────────────────────────
class _Block:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _Usage:
    input_tokens = 1000
    output_tokens = 1000
    cache_creation_input_tokens = 0
    cache_read_input_tokens = 0


class FakeLLM:
    """Modèle doublé qui redemande un outil à l'infini."""

    def __init__(self, guard: Guard, budget_exceeded: bool = False):
        from agent.llm import Usage

        self.guard = guard
        self.usage = Usage()
        self._budget_exceeded = budget_exceeded
        self.calls = 0

    def over_budget(self) -> bool:
        return self._budget_exceeded

    async def call_model(self, messages):
        self.calls += 1
        self.usage.add(_Usage())
        return _Block(
            stop_reason="tool_use",
            usage=_Usage(),
            content=[
                _Block(type="text", text="je continue"),
                _Block(type="tool_use", id=f"t{self.calls}", name="run_shell",
                       input={"command": "echo boucle"}),
            ],
        )

    async def execute_tools(self, content):
        return [
            {"type": "tool_result", "tool_use_id": b.id, "content": "ok", "is_error": False}
            for b in content
            if getattr(b, "type", None) == "tool_use"
        ]


async def test_guardrails(guard: Guard) -> None:
    from agent.graph import RECURSION_LIMIT, build_graph, tool_calls_of_content

    print("\n[5] Garde-fous de coût")

    llm = FakeLLM(guard)
    state = await build_graph(llm).ainvoke(
        {"messages": [{"role": "user", "content": "boucle"}], "turns": 0, "halted": None},
        config={"recursion_limit": RECURSION_LIMIT},
    )
    check(
        f"arrêt au plafond de {config.MAX_TURNS} tours",
        state["halted"] == "max_turns" and llm.calls == config.MAX_TURNS,
        f"halted={state['halted']} calls={llm.calls}",
    )

    last = state["messages"][-1]
    dangling = last["role"] == "assistant" and tool_calls_of_content(last["content"])
    check("historique refermé proprement (pas de tool_use orphelin)", not dangling)

    check(
        "coût en tokens comptabilisé",
        llm.usage.cost_usd > 0 and llm.usage.model_calls == config.MAX_TURNS,
        llm.usage.format(),
    )

    llm2 = FakeLLM(guard, budget_exceeded=True)
    state2 = await build_graph(llm2).ainvoke(
        {"messages": [{"role": "user", "content": "boucle"}], "turns": 0, "halted": None},
        config={"recursion_limit": RECURSION_LIMIT},
    )
    check(
        "arrêt au plafond de budget",
        state2["halted"] == "budget" and llm2.calls == 0,
        f"halted={state2['halted']}",
    )



# ── 8. Pipeline complet (transport HTTP simulé) ──────────────────────────────
async def test_pipeline(guard: Guard) -> None:
    """Vérifie la forme de la requête et la boucle d'outils, sans clé API."""
    import anthropic
    import httpx

    from agent.graph import RECURSION_LIMIT, build_graph
    from agent.llm import LLM
    from tools.files import FilesystemTools

    print("\n[8] Pipeline complet — requête, boucle d'outils, réponse")
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        if len(captured) == 1:
            content = [
                {"type": "text", "text": "Je regarde le dossier."},
                {"type": "tool_use", "id": "toolu_1", "name": "list_directory",
                 "input": {"path": "."}},
            ]
            stop = "tool_use"
        else:
            content = [{"type": "text", "text": "Le dossier contient notes.txt."}]
            stop = "end_turn"
        return httpx.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant",
            "model": config.MODEL, "content": content, "stop_reason": stop,
            "stop_sequence": None,
            "usage": {"input_tokens": 1200, "output_tokens": 80,
                      "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
        })

    async with FilesystemTools(guard) as files:
        llm = LLM(guard, files)
        llm.client = anthropic.AsyncAnthropic(
            api_key="test",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        state = await build_graph(llm).ainvoke(
            {"messages": [{"role": "user", "content": "liste le dossier"}],
             "turns": 0, "halted": None},
            config={"recursion_limit": RECURSION_LIMIT},
        )

    request = captured[0]
    check("modèle et réflexion adaptative dans la requête",
          request["model"] == config.MODEL and request["thinking"] == {"type": "adaptive"},
          str(request.get("thinking")))
    check("effort transmis, aucun paramètre d'échantillonnage",
          request["output_config"] == {"effort": config.EFFORT}
          and not {"temperature", "top_p", "top_k"} & set(request),
          str(request.get("output_config")))
    check("outils fichiers présentés avant le terminal",
          request["tools"][-1]["name"] == "run_shell"
          and request["tools"][0]["name"] != "run_shell",
          request["tools"][0]["name"])
    check("boucle outil complète (2 appels modèle)", len(captured) == 2, str(len(captured)))

    tool_results = [
        m for m in state["messages"]
        if m["role"] == "user" and isinstance(m["content"], list)
    ]
    check("résultat d'outil réinjecté au modèle",
          bool(tool_results) and "notes.txt" in tool_results[0]["content"][0]["content"])
    check("réponse finale restituée",
          "notes.txt" in text_of_last_assistant(state["messages"]))


def text_of_last_assistant(messages: list[dict]) -> str:
    for message in reversed(messages):
        if message["role"] == "assistant":
            for block in message["content"]:
                if getattr(block, "type", None) == "text":
                    return block.text
    return ""


# ── 6. Journal ───────────────────────────────────────────────────────────────
def test_journal(guard: Guard) -> None:
    print("\n[6] Journal des actions")
    lines = [json.loads(l) for l in guard.journal_path.read_text().splitlines() if l.strip()]
    calls = [r for r in lines if r["event"] == "tool_call"]
    denied = [r for r in lines if r["event"] == "tool_denied"]
    confirms = [r for r in lines if r["event"] == "confirmation"]

    check("chaque appel d'outil est journalisé", len(calls) >= 6, str(len(calls)))
    check(
        "outil, arguments et résultat sont enregistrés",
        all({"tool", "args", "result"} <= set(r) for r in calls),
    )
    check("les refus de périmètre sont journalisés", len(denied) >= 3, str(len(denied)))
    check("les confirmations sont journalisées", len(confirms) >= 3, str(len(confirms)))


# ── 7. Absence de pilotage d'écran ───────────────────────────────────────────
def test_scope() -> None:
    print("\n[7] Périmètre du sprint")
    root = Path(__file__).resolve().parent.parent
    sources = [
        p for p in root.rglob("*.py")
        if ".venv" not in p.parts
        and "__pycache__" not in p.parts
        and p != Path(__file__).resolve()  # ce fichier contient la liste elle-même
    ]
    banned = ("computer_20", "computer_use", "screenshot", "pyautogui", "mouse_move")
    hits = [
        f"{p.name}:{term}"
        for p in sources
        for term in banned
        if term in p.read_text(encoding="utf-8").lower()
    ]
    check("aucune trace de pilotage d'écran dans le code", not hits, ", ".join(hits))


async def main() -> int:
    workspace = Path(tempfile.mkdtemp(prefix="agent-selftest-"))
    journal = workspace.parent / f"{workspace.name}-journal.jsonl"
    guard = Guard(workspace=workspace, journal_path=journal, auto_confirm=True)

    print(f"Dossier de travail de test : {workspace}")
    await test_files(guard)
    await test_shell(guard)
    await test_guardrails(guard)
    await test_pipeline(guard)
    test_journal(guard)
    test_scope()

    total = len(PASSED) + len(FAILED)
    print(f"\n{'─' * 62}\n  {len(PASSED)}/{total} vérifications passées")
    if FAILED:
        print("  Échecs : " + ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
