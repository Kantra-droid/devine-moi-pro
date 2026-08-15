"""Outil natif d'exécution de commande système.

Passe systématiquement par le garde : périmètre d'abord, confirmation ensuite,
journal dans tous les cas. La commande s'exécute avec le dossier de travail
comme répertoire courant.
"""
from __future__ import annotations

import asyncio
from typing import Any

import config
from safety.guard import ConfirmationDenied, Guard, PerimeterError

SHELL_TOOL: dict[str, Any] = {
    "name": "run_shell",
    "description": (
        "Exécute une commande shell dans le dossier de travail et renvoie sa sortie "
        "(stdout + stderr) ainsi que son code de retour.\n\n"
        "À utiliser pour : lancer un script ou un test, invoquer git, un gestionnaire "
        "de paquets, un compilateur, ou tout programme externe.\n\n"
        "NE PAS utiliser pour lire, écrire, modifier ou lister des fichiers : les "
        "outils fichiers dédiés (read_text_file, write_file, edit_file, "
        "list_directory, search_files…) sont plus fiables et doivent être préférés "
        "dès qu'ils suffisent à la tâche. N'emploie cat, ls, echo >, sed -i ou "
        "équivalents que si aucun outil fichier ne peut faire le travail.\n\n"
        "Les commandes sortant du dossier de travail sont refusées, et les commandes "
        "destructrices demandent une confirmation à l'utilisateur."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "La commande shell à exécuter, en une seule ligne.",
            }
        },
        "required": ["command"],
    },
}


async def run_shell(tool_input: dict[str, Any], guard: Guard) -> tuple[str, bool]:
    """Exécute une commande système. Retourne (texte, is_error)."""
    command = (tool_input.get("command") or "").strip()
    if not command:
        return "Erreur : aucune commande fournie.", True

    # 1. Périmètre.
    try:
        guard.check_shell_command(command)
    except PerimeterError as exc:
        guard.log("tool_denied", tool="run_shell", args=tool_input, reason=str(exc))
        return str(exc), True

    # 2. Confirmation si destructive.
    decision = guard.assess_shell(command)
    if decision.destructive:
        try:
            await guard.confirm("run_shell", f"{decision.reason} — « {command} »")
        except ConfirmationDenied as exc:
            guard.log("tool_denied", tool="run_shell", args=tool_input, reason=str(exc))
            return f"{exc} La commande n'a pas été exécutée.", True

    # 3. Exécution + journal.
    process = await asyncio.create_subprocess_shell(
        command,
        cwd=str(guard.workspace),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        stdout, _ = await asyncio.wait_for(
            process.communicate(), timeout=config.SHELL_TIMEOUT
        )
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        message = f"Erreur : commande interrompue après {config.SHELL_TIMEOUT}s."
        guard.log("tool_call", family="shell", tool="run_shell", args=tool_input,
                  ok=False, result=message)
        return message, True

    output = stdout.decode("utf-8", errors="replace")
    if len(output) > config.MAX_TOOL_OUTPUT:
        output = output[: config.MAX_TOOL_OUTPUT] + "\n… [sortie tronquée]"

    code = process.returncode
    text = f"[code de retour : {code}]\n{output}" if output else f"[code de retour : {code}]"

    guard.log("tool_call", family="shell", tool="run_shell", args=tool_input,
              ok=(code == 0), returncode=code, result=output[:500])
    return text, code != 0
