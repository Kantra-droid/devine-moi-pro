"""Configuration centrale de l'agent.

Toutes les valeurs sont surchargeables par variables d'environnement (.env).
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _flag(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "oui"}


# ── Périmètre ────────────────────────────────────────────────────────────────
# Dossier de travail unique : TOUT accès fichier et TOUTE commande y sont confinés.
WORKSPACE = Path(os.getenv("AGENT_WORKSPACE", "./workspace")).expanduser().resolve()

# ── Modèle ───────────────────────────────────────────────────────────────────
# Claude Sonnet 5 : bon équilibre coût/qualité pour l'agentique.
MODEL = os.getenv("AGENT_MODEL", "claude-sonnet-5")
MAX_TOKENS = int(os.getenv("AGENT_MAX_TOKENS", "8000"))
# low | medium | high | xhigh | max  (défaut API : high)
EFFORT = os.getenv("AGENT_EFFORT", "medium")

# ── Garde-fous de coût ───────────────────────────────────────────────────────
# Nombre maximum d'allers-retours modèle par exécution.
MAX_TURNS = int(os.getenv("AGENT_MAX_TURNS", "12"))
# Plafond de dépense cumulée sur la session (USD). 0 = pas de plafond.
BUDGET_USD = float(os.getenv("AGENT_BUDGET_USD", "1.00"))

# Tarifs Claude Sonnet 5, en USD par million de tokens.
# Tarif catalogue 3.00 / 15.00 ; tarif de lancement 2.00 / 10.00 jusqu'au 31/08/2026.
PRICE_INPUT_PER_MTOK = float(os.getenv("AGENT_PRICE_INPUT", "3.00"))
PRICE_OUTPUT_PER_MTOK = float(os.getenv("AGENT_PRICE_OUTPUT", "15.00"))
PRICE_CACHE_WRITE_PER_MTOK = PRICE_INPUT_PER_MTOK * 1.25
PRICE_CACHE_READ_PER_MTOK = PRICE_INPUT_PER_MTOK * 0.10

# ── Journal ──────────────────────────────────────────────────────────────────
# Hors du workspace : l'agent ne doit pas pouvoir réécrire son propre journal.
JOURNAL_PATH = Path(os.getenv("AGENT_JOURNAL", "./logs/journal.jsonl")).expanduser().resolve()

# ── Sécurité ─────────────────────────────────────────────────────────────────
# Confirme automatiquement les actions destructrices (tests non interactifs UNIQUEMENT).
AUTO_CONFIRM = _flag("AGENT_AUTO_CONFIRM")
# Délai maximum d'une commande shell (secondes).
SHELL_TIMEOUT = int(os.getenv("AGENT_SHELL_TIMEOUT", "60"))
# Troncature de la sortie d'un outil renvoyée au modèle (caractères).
MAX_TOOL_OUTPUT = int(os.getenv("AGENT_MAX_TOOL_OUTPUT", "20000"))

# ── Serveur MCP « filesystem » ───────────────────────────────────────────────
MCP_FS_COMMAND = os.getenv("AGENT_MCP_COMMAND", "npx")
MCP_FS_ARGS = ["-y", "@modelcontextprotocol/server-filesystem"]

# Outils fichiers exposés au modèle (le serveur en publie davantage ;
# on garde une surface réduite et lisible).
FS_TOOLS_ALLOWLIST = (
    "read_text_file",
    "read_multiple_files",
    "write_file",
    "edit_file",
    "create_directory",
    "list_directory",
    "directory_tree",
    "move_file",
    "search_files",
    "get_file_info",
)
