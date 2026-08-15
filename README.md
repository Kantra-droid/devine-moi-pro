# Agent unifié — Sprint 1

Agent local à usage interne : l'utilisateur décrit une tâche en langage naturel,
l'agent choisit seul le bon outil, exécute, et rend compte.

Ce sprint pose la fondation : **fichiers + commandes système**, dans un dossier
de travail unique, avec confirmation des actions destructrices et journal de
toutes les actions.

## Installation

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # puis renseigner ANTHROPIC_API_KEY
```

Node.js est requis : les outils fichiers passent par le serveur MCP officiel
`@modelcontextprotocol/server-filesystem`, lancé automatiquement via `npx`.

## Utilisation

```bash
python main.py
```

```
› liste les fichiers du dossier et résume ce que fait chacun
› crée un script hello.py qui affiche la date, puis lance-le
› /coût
› /quitter
```

Commandes : `/aide`, `/coût`, `/reset`, `/quitter`.

## Architecture

| Fichier | Rôle |
| --- | --- |
| `main.py` | Boucle en ligne de commande |
| `agent/graph.py` | Flux d'orchestration et état (LangGraph) |
| `agent/llm.py` | Appel du modèle + exécution des outils (SDK Anthropic) |
| `tools/files.py` | Outils fichiers via le serveur MCP « filesystem » |
| `tools/shell.py` | Outil natif d'exécution de commande |
| `safety/guard.py` | Périmètre, confirmation, journal |
| `config.py` | Dossier de travail, modèle, plafonds, tarifs |
| `tests/selftest.py` | Banc de test hors-ligne (sans clé API) |

Le graphe est la boucle-agent classique :

```
START → call_model ─┬─(tool_use)→ execute_tools ─┐
                    │                            │
                    └─(fin / plafond)→ finalize  │
                                          ↓      │
                                         END  ←──┘
```

### Choix de l'outil

La priorité aux outils fichiers sur le terminal est portée par trois éléments :
l'ordre des outils dans la requête (fichiers d'abord), une règle explicite du
prompt système, et la description de `run_shell` qui renvoie vers les outils
fichiers dès qu'ils suffisent.

## Modèle de sécurité

Trois couches, appliquées dans cet ordre à chaque appel d'outil :

1. **Périmètre** — le chemin ou la commande est résolu puis vérifié contre le
   dossier de travail. `Path.resolve()` déréférence les liens symboliques, ce
   qui bloque l'évasion par symlink. Les outils fichiers sont en outre confinés
   une seconde fois par le serveur MCP, à qui l'on ne déclare que ce dossier.
2. **Confirmation** — les actions destructrices ou irréversibles (suppression,
   écrasement d'un fichier existant, déplacement, `git push`, redirection `>`…)
   demandent une validation explicite. Un refus est renvoyé au modèle comme
   résultat d'outil : il en est informé et n'a rien exécuté.
3. **Journal** — chaque appel, refus et confirmation est écrit en JSONL dans
   `logs/journal.jsonl`, avec l'outil, les arguments et le résultat. Le journal
   est **hors du dossier de travail** : l'agent ne peut pas le réécrire.

### Garde-fous de coût

- `AGENT_MAX_TURNS` — plafond d'allers-retours modèle par exécution. Atteint, la
  boucle s'arrête et l'historique est refermé proprement.
- `AGENT_BUDGET_USD` — plafond de dépense cumulée sur la session, vérifié avant
  chaque appel modèle.
- Le coût en tokens est affiché après chaque exécution et en fin de session.

### Limites connues

**Le confinement du shell est une défense en profondeur, pas un bac à sable.**
La commande s'exécute dans un shell réel, avec les droits du processus. Le garde
analyse la commande (tokens de chemin résolus contre le dossier de travail,
commandes d'élévation de privilèges refusées) et fixe le répertoire courant,
mais une commande suffisamment tordue — substitution de commande construisant un
chemin à l'exécution, par exemple — peut le contourner. Pour un confinement
réel, il faudrait exécuter l'agent dans un conteneur ou une VM dédiée. Les
outils **fichiers**, eux, sont confinés de façon fiable par le serveur MCP.

Le tarif utilisé pour l'affichage du coût est celui du catalogue Sonnet 5
(3 $ / 15 $ par million de tokens) ; il est surchargeable dans `.env`.

## Tests

```bash
python tests/selftest.py
```

31 vérifications, sans clé API : outils fichiers de bout en bout contre le vrai
serveur MCP, refus hors périmètre, confirmations, journal, plafonds de tours et
de budget (avec un modèle doublé), et pipeline complet contre un transport HTTP
simulé (forme de la requête, boucle d'outils, réponse).
