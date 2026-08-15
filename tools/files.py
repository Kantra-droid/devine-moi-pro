"""Outils fichiers, via le serveur MCP « filesystem ».

Le serveur officiel `@modelcontextprotocol/server-filesystem` est lancé en
sous-processus (stdio), avec le dossier de travail comme unique répertoire
autorisé. Le périmètre est donc vérifié deux fois : par notre garde avant
l'appel, et par le serveur lui-même — qui refuse tout chemin hors de la liste
qu'on lui a passée au démarrage.
"""
from __future__ import annotations

from contextlib import AsyncExitStack
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import config
from safety.guard import ConfirmationDenied, Guard, PerimeterError


class FilesystemTools:
    """Client MCP filesystem, utilisable comme gestionnaire de contexte async."""

    def __init__(self, guard: Guard) -> None:
        self.guard = guard
        self._stack = AsyncExitStack()
        self._session: ClientSession | None = None
        self._schemas: list[dict[str, Any]] = []

    async def __aenter__(self) -> "FilesystemTools":
        params = StdioServerParameters(
            command=config.MCP_FS_COMMAND,
            args=[*config.MCP_FS_ARGS, str(self.guard.workspace)],
        )
        read, write = await self._stack.enter_async_context(stdio_client(params))
        self._session = await self._stack.enter_async_context(ClientSession(read, write))
        await self._session.initialize()

        listing = await self._session.list_tools()
        # mcp >= 2.0 expose les champs en snake_case (input_schema, is_error).
        self._schemas = [
            {
                "name": tool.name,
                "description": tool.description or "",
                "input_schema": tool.input_schema,
            }
            for tool in listing.tools
            if tool.name in config.FS_TOOLS_ALLOWLIST
        ]
        self.guard.log(
            "mcp_connected",
            server="filesystem",
            workspace=str(self.guard.workspace),
            tools=[schema["name"] for schema in self._schemas],
        )
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self._stack.aclose()
        self._session = None

    @property
    def tool_names(self) -> set[str]:
        return {schema["name"] for schema in self._schemas}

    def anthropic_tools(self) -> list[dict[str, Any]]:
        """Définitions d'outils au format attendu par l'API Messages."""
        return list(self._schemas)

    async def call(self, name: str, tool_input: dict[str, Any]) -> tuple[str, bool]:
        """Exécute un outil fichier. Retourne (texte, is_error)."""
        if self._session is None:
            raise RuntimeError("Session MCP non initialisée.")

        # 1. Périmètre, avant tout appel réseau.
        try:
            self.guard.check_paths_in_args(tool_input)
        except PerimeterError as exc:
            self.guard.log("tool_denied", tool=name, args=tool_input, reason=str(exc))
            return str(exc), True

        # 2. Confirmation si l'action est irréversible.
        decision = self.guard.assess_file_tool(name, tool_input)
        if decision.destructive:
            try:
                await self.guard.confirm(name, decision.reason or "")
            except ConfirmationDenied as exc:
                self.guard.log("tool_denied", tool=name, args=tool_input, reason=str(exc))
                return f"{exc} L'action n'a pas été effectuée.", True

        # 3. Exécution + journal.
        result = await self._session.call_tool(name, tool_input)
        text = "\n".join(
            block.text for block in result.content if getattr(block, "text", None)
        )
        if len(text) > config.MAX_TOOL_OUTPUT:
            text = text[: config.MAX_TOOL_OUTPUT] + "\n… [sortie tronquée]"

        self.guard.log(
            "tool_call",
            family="files",
            tool=name,
            args=tool_input,
            ok=not result.is_error,
            result=text[:500],
        )
        return text, bool(result.is_error)
