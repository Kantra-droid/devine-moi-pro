"""Appel du modèle et exécution des outils, via le SDK Anthropic.

Le modèle par défaut est Claude Sonnet 5 (`claude-sonnet-5`) : bon équilibre
coût/qualité pour de l'agentique. Il n'accepte pas de paramètres
d'échantillonnage (`temperature`, `top_p`, `top_k`) et utilise la réflexion
adaptative — la profondeur se règle avec `output_config.effort`.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from anthropic import AsyncAnthropic

import config
from safety.guard import Guard
from tools.files import FilesystemTools
from tools.shell import SHELL_TOOL, run_shell

SYSTEM_PROMPT = """Tu es un agent local qui aide un consultant IA sur son poste de travail.

Tu opères exclusivement dans un dossier de travail unique : {workspace}
Tous les chemins que tu manipules sont relatifs à ce dossier.

# Choix de l'outil

Deux familles d'outils sont à ta disposition, dans cet ordre de priorité :

1. **Outils fichiers** (read_text_file, write_file, edit_file, list_directory,
   directory_tree, search_files, create_directory, move_file, get_file_info…) —
   pour tout ce qui touche au contenu ou à l'arborescence des fichiers.
2. **Terminal** (run_shell) — pour exécuter des programmes : scripts, tests,
   git, gestionnaires de paquets, compilateurs.

Quand les deux permettraient de faire la tâche, prends toujours l'outil fichier.
Lire un fichier se fait avec read_text_file, pas avec `cat` ; lister un dossier
avec list_directory, pas avec `ls` ; écrire avec write_file, pas avec `echo >`.
Ne descends au terminal que lorsque aucun outil fichier ne peut faire le travail.

# Sécurité

Les actions destructrices ou irréversibles (suppression, écrasement d'un fichier
existant, git push…) déclenchent une demande de confirmation à l'utilisateur.
Si une action est refusée ou sort du dossier de travail, l'outil te le dira :
n'insiste pas et ne cherche pas de contournement — explique la situation à
l'utilisateur et propose une alternative.

# Réponses

Réponds en français, de façon concise. Dis ce que tu as fait et ce que tu as
trouvé ; n'ajoute ni préambule ni récapitulatif superflu. Si une commande a
échoué, donne la sortie réelle plutôt que de la paraphraser."""


@dataclass
class Usage:
    """Compteur de tokens et de coût, cumulé sur la session."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    model_calls: int = 0

    def add(self, usage: Any) -> None:
        self.model_calls += 1
        self.input_tokens += getattr(usage, "input_tokens", 0) or 0
        self.output_tokens += getattr(usage, "output_tokens", 0) or 0
        self.cache_write_tokens += getattr(usage, "cache_creation_input_tokens", 0) or 0
        self.cache_read_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0

    @property
    def cost_usd(self) -> float:
        per_mtok = 1_000_000
        return (
            self.input_tokens * config.PRICE_INPUT_PER_MTOK
            + self.output_tokens * config.PRICE_OUTPUT_PER_MTOK
            + self.cache_write_tokens * config.PRICE_CACHE_WRITE_PER_MTOK
            + self.cache_read_tokens * config.PRICE_CACHE_READ_PER_MTOK
        ) / per_mtok

    def snapshot(self) -> "Usage":
        return Usage(**vars(self))

    def since(self, earlier: "Usage") -> "Usage":
        return Usage(
            input_tokens=self.input_tokens - earlier.input_tokens,
            output_tokens=self.output_tokens - earlier.output_tokens,
            cache_write_tokens=self.cache_write_tokens - earlier.cache_write_tokens,
            cache_read_tokens=self.cache_read_tokens - earlier.cache_read_tokens,
            model_calls=self.model_calls - earlier.model_calls,
        )

    def format(self) -> str:
        parts = [
            f"{self.input_tokens} entrée",
            f"{self.output_tokens} sortie",
        ]
        if self.cache_read_tokens:
            parts.append(f"{self.cache_read_tokens} cache-lu")
        if self.cache_write_tokens:
            parts.append(f"{self.cache_write_tokens} cache-écrit")
        return f"{' / '.join(parts)} tokens — ${self.cost_usd:.4f}"


class LLM:
    """Enveloppe le client Anthropic et l'exécution des outils."""

    def __init__(self, guard: Guard, files: FilesystemTools) -> None:
        self.guard = guard
        self.files = files
        self.client = AsyncAnthropic()
        self.usage = Usage()
        self.system_prompt = SYSTEM_PROMPT.format(workspace=guard.workspace)

    @property
    def tools(self) -> list[dict[str, Any]]:
        """Outils fichiers d'abord : leur ordre reflète la priorité voulue."""
        return [*self.files.anthropic_tools(), SHELL_TOOL]

    def over_budget(self) -> bool:
        return bool(config.BUDGET_USD) and self.usage.cost_usd >= config.BUDGET_USD

    async def call_model(self, messages: list[dict[str, Any]]) -> Any:
        response = await self.client.messages.create(
            model=config.MODEL,
            max_tokens=config.MAX_TOKENS,
            system=self.system_prompt,
            messages=messages,
            tools=self.tools,
            thinking={"type": "adaptive"},
            output_config={"effort": config.EFFORT},
        )
        self.usage.add(response.usage)
        self.guard.log(
            "model_call",
            model=config.MODEL,
            stop_reason=response.stop_reason,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
        )
        return response

    async def execute_tools(self, content: list[Any]) -> list[dict[str, Any]]:
        """Exécute chaque bloc tool_use et renvoie les blocs tool_result."""
        results: list[dict[str, Any]] = []
        for block in content:
            if getattr(block, "type", None) != "tool_use":
                continue

            tool_input = dict(block.input or {})
            if block.name == SHELL_TOOL["name"]:
                text, is_error = await run_shell(tool_input, self.guard)
            elif block.name in self.files.tool_names:
                text, is_error = await self.files.call(block.name, tool_input)
            else:
                text, is_error = f"Outil inconnu : {block.name}", True

            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": text or "(aucune sortie)",
                    "is_error": is_error,
                }
            )
        return results


def text_of(response: Any) -> str:
    """Concatène les blocs texte d'une réponse."""
    return "\n".join(
        block.text for block in response.content if getattr(block, "type", None) == "text"
    ).strip()


def tool_calls_of(response: Any) -> list[Any]:
    return [b for b in response.content if getattr(b, "type", None) == "tool_use"]
