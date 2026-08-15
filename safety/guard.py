"""Garde de sécurité : périmètre, confirmation, journal.

Trois responsabilités, dans cet ordre d'application :

1. **Périmètre** — tout chemin et toute commande sont confinés à `config.WORKSPACE`.
2. **Confirmation** — toute action destructrice ou irréversible est validée par
   l'utilisateur avant exécution.
3. **Journal** — chaque action (outil, arguments, résultat) est écrite en JSONL.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import config


class PerimeterError(Exception):
    """Levée quand une action sortirait du dossier de travail."""


class ConfirmationDenied(Exception):
    """Levée quand l'utilisateur refuse une action destructrice."""


# Répertoires système d'où un exécutable absolu est toléré comme *commande*
# (ex. /usr/bin/python3). Ils ne sont jamais accessibles en lecture/écriture.
_ALLOWED_BIN_DIRS = ("/usr/bin/", "/bin/", "/usr/local/bin/", "/usr/sbin/", "/sbin/")

# Commandes interdites quel que soit le contexte : élévation de privilèges ou
# atteinte à la machine hôte, hors de portée d'un agent confiné à un dossier.
_FORBIDDEN_COMMANDS = {
    "sudo", "su", "doas", "chroot", "mount", "umount", "systemctl", "service",
    "shutdown", "reboot", "halt", "poweroff", "mkfs", "fdisk", "insmod", "modprobe",
    "useradd", "usermod", "passwd", "visudo", "iptables",
}

# Actions destructrices ou irréversibles → confirmation explicite.
# (motif, libellé affiché à l'utilisateur)
_DESTRUCTIVE_SHELL_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\brm\b"), "suppression de fichiers (rm)"),
    (re.compile(r"\brmdir\b"), "suppression de répertoire (rmdir)"),
    (re.compile(r"\bshred\b"), "destruction de fichier (shred)"),
    (re.compile(r"\btruncate\b"), "troncature de fichier (truncate)"),
    (re.compile(r"\bdd\b"), "écriture disque brute (dd)"),
    (re.compile(r"\bmv\b"), "déplacement/renommage (mv)"),
    (re.compile(r"\bchmod\b"), "changement de permissions (chmod)"),
    (re.compile(r"\bchown\b"), "changement de propriétaire (chown)"),
    (re.compile(r"(?<!>)>(?!>)"), "écrasement par redirection (>)"),
    (re.compile(r"\bgit\s+push\b"), "publication Git (git push)"),
    (re.compile(r"\bgit\s+reset\s+--hard\b"), "réinitialisation Git destructive"),
    (re.compile(r"\bgit\s+clean\b"), "nettoyage Git (git clean)"),
    (re.compile(r"\bgit\s+checkout\s+--\s"), "abandon de modifications Git"),
    (re.compile(r"\bnpm\s+publish\b"), "publication npm"),
    (re.compile(r"\bcurl\b.*-X\s*(POST|PUT|DELETE|PATCH)"), "requête HTTP mutante"),
)


@dataclass
class Decision:
    """Verdict du garde sur une action, avant exécution."""

    destructive: bool
    reason: str | None = None


class Guard:
    def __init__(
        self,
        workspace: Path | None = None,
        journal_path: Path | None = None,
        auto_confirm: bool | None = None,
    ) -> None:
        self.workspace = (workspace or config.WORKSPACE).resolve()
        self.journal_path = journal_path or config.JOURNAL_PATH
        self.auto_confirm = config.AUTO_CONFIRM if auto_confirm is None else auto_confirm
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.journal_path.parent.mkdir(parents=True, exist_ok=True)

    # ── 1. Périmètre ─────────────────────────────────────────────────────────
    def resolve(self, raw_path: str) -> Path:
        """Résout un chemin dans le workspace, ou lève PerimeterError.

        Les chemins relatifs sont interprétés depuis le workspace. `resolve()`
        déréférence les liens symboliques, ce qui bloque l'évasion par symlink.
        """
        candidate = Path(raw_path).expanduser()
        if not candidate.is_absolute():
            candidate = self.workspace / candidate
        resolved = candidate.resolve()
        if resolved != self.workspace and self.workspace not in resolved.parents:
            raise PerimeterError(
                f"Accès refusé : « {raw_path} » est hors du dossier de travail "
                f"({self.workspace})."
            )
        return resolved

    def check_paths_in_args(self, tool_input: dict[str, Any]) -> None:
        """Valide tous les arguments qui désignent un chemin."""
        for key in ("path", "source", "destination"):
            value = tool_input.get(key)
            if isinstance(value, str):
                self.resolve(value)
        paths = tool_input.get("paths")
        if isinstance(paths, list):
            for value in paths:
                if isinstance(value, str):
                    self.resolve(value)

    def check_shell_command(self, command: str) -> None:
        """Refuse une commande qui sortirait du périmètre.

        Défense en profondeur, pas un bac à sable : la commande s'exécute dans
        un shell réel avec les droits du processus. Voir README.md § Limites.
        """
        try:
            lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
            lexer.whitespace_split = True
            tokens = list(lexer)
        except ValueError as exc:
            raise PerimeterError(f"Commande non analysable : {exc}") from exc
        if not tokens:
            raise PerimeterError("Commande vide.")

        # Un token est en « position de commande » au début, ou juste après un
        # opérateur shell — c'est là seulement qu'un nom interdit est un exécutable.
        operators = {"|", "||", "&", "&&", ";", ";;", "(", ")"}
        at_command_position = True

        for index, token in enumerate(tokens):
            if token in operators:
                at_command_position = True
                continue
            if token in {"<", ">", ">>", "2>", "&>"}:
                continue

            was_command_position = at_command_position
            at_command_position = False

            if was_command_position and os.path.basename(token) in _FORBIDDEN_COMMANDS:
                raise PerimeterError(
                    f"Commande interdite : « {os.path.basename(token)} » "
                    f"sort du périmètre de l'agent."
                )

            looks_like_path = (
                "/" in token or token.startswith("~") or token.startswith("..")
            )
            if not looks_like_path:
                continue

            # L'exécutable lui-même peut être un binaire système en lecture seule.
            if was_command_position and token.startswith(_ALLOWED_BIN_DIRS):
                continue

            self.resolve(token)

    # ── 2. Confirmation ──────────────────────────────────────────────────────
    def assess_shell(self, command: str) -> Decision:
        for pattern, label in _DESTRUCTIVE_SHELL_PATTERNS:
            if pattern.search(command):
                return Decision(True, label)
        return Decision(False)

    def assess_file_tool(self, tool_name: str, tool_input: dict[str, Any]) -> Decision:
        """Seuls l'écrasement d'un fichier existant et le déplacement sont irréversibles."""
        if tool_name == "write_file":
            raw = tool_input.get("path", "")
            try:
                target = self.resolve(raw) if isinstance(raw, str) else None
            except PerimeterError:
                return Decision(False)
            if target is not None and target.exists():
                return Decision(True, f"écrasement du fichier existant « {raw} »")
        elif tool_name == "move_file":
            src = tool_input.get("source", "?")
            dst = tool_input.get("destination", "?")
            return Decision(True, f"déplacement de « {src} » vers « {dst} »")
        return Decision(False)

    async def confirm(self, action: str, detail: str) -> None:
        """Demande une validation explicite ; lève ConfirmationDenied si refus."""
        if self.auto_confirm:
            self.log("confirmation", action=action, detail=detail, granted=True, auto=True)
            return

        prompt = (
            f"\n  ⚠️  Action destructrice : {action}\n"
            f"      {detail}\n"
            f"      Confirmer ? [o/N] "
        )
        answer = (await asyncio.to_thread(input, prompt)).strip().lower()
        granted = answer in {"o", "oui", "y", "yes"}
        self.log("confirmation", action=action, detail=detail, granted=granted)
        if not granted:
            raise ConfirmationDenied(f"Action refusée par l'utilisateur : {action}")

    # ── 3. Journal ───────────────────────────────────────────────────────────
    def log(self, event: str, **fields: Any) -> None:
        record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, **fields}
        line = json.dumps(record, ensure_ascii=False, default=str)
        with self.journal_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
