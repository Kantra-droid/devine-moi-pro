# CLAUDE.md

Guidance for AI assistants working in this repository.

## Two unrelated projects live here

This repository holds two codebases with nothing in common. Check which one a
task belongs to before making changes:

1. **Devine-Moi Pro** — the original project: a single-file French party game
   (`index.html`). Documented below.
2. **Agent unifié (Sprint 1)** — a Python CLI agent (`main.py`, `agent/`,
   `tools/`, `safety/`, `config.py`) that picks between file tools and shell
   commands inside a confined working directory. It shares no code, no
   dependencies, and no build with the game. **See `README.md` for its
   architecture, security model, and tests** — that file is the authority for
   agent work; the sections below do not apply to it.

## What the game project is

**Devine-Moi Pro** — a French-language party word-guessing game ("guess the word I'm
describing"), designed mobile-first as a single-page web app. Players take turns
describing words while the others guess; the app tracks the timer, scores, and rounds.

Current version: **v3.0** (the version badge is hardcoded in the setup screen header).

## Repository layout

```
.
├── index.html   # The entire game: markup + CSS + JS
└── CLAUDE.md    # This file
```

That is not an abbreviation — `index.html` (~1000 lines) is the game's **only**
source file. (The Python files at the repository root belong to the separate
agent project — see `README.md`.)

**There is no build step, no package manager, no bundler, no test suite, no linter,
and no dependencies.** Do not add `package.json`, a framework, or a build pipeline
unless the user explicitly asks. The single-file, zero-dependency design is a
deliberate constraint: the file can be opened directly in a browser or dropped on any
static host.

### Internal structure of `index.html`

| Lines (approx.) | Contents |
| --- | --- |
| 1–8 | `<head>`, mobile viewport meta (`user-scalable=no`), theme color |
| 9–327 | `<style>` — all CSS |
| 329–439 | `<body>` — the three screens' markup |
| 440–1035 | `<script>` — all JavaScript |

Line numbers drift with edits; locate code by the section banner comments instead
(see Conventions).

## Running and testing

```bash
# Just open it — no server required for basic use
xdg-open index.html

# Or serve it (closer to production, avoids any file:// quirks)
python3 -m http.server 8000   # then visit http://localhost:8000
```

Verification is **manual, in a browser** — preferably with device emulation at a
narrow viewport, since the layout is capped at `max-width: 420px`. There are no
automated tests. After any change, walk the full flow:

1. Setup: add/remove players (min 2, max 8), switch category tabs, pick a mode,
   pick words-per-round, adjust the timer, toggle infinite timer.
2. Start: 3-2-1-GO countdown → words load from Supabase → word card flips in.
3. Play: award points, skip, let the timer run out, pause/resume/reset.
4. End of round: confetti → scores screen → podium count-up animation.
5. Continue (next round) and New game (back to setup) — both must render a
   populated screen, never a blank one.

Also worth checking: offline behavior (the `offlineBanner` shows when
`navigator.onLine` is false) and a mode whose Supabase category returns no rows.

## Architecture

### Screens

Three screens live in the DOM simultaneously; exactly one is visible.

- `#setupScreen` — players, mode, words/round, timer
- `#playingScreen` — timer, word card, scoring buttons
- `#scoresScreen` — podium, stats, continue/new-game

`showScreen(name)` hides all `.screen` elements, shows `#<name>Screen`, forces a
reflow (`void next.offsetWidth`) to restart the CSS entrance animation, and sets
`document.body.className = name + '-screen'` — the body class is what selects the
screen's animated background gradient.

### Global state

A single mutable object named `G` holds *all* runtime state:

```js
let G = {
    players:[''], gameMode:'general', wordsPerRound:5,
    currentWordIndex:0, currentWord:null, scores:{},
    timer:60, timeLeft:60, isTimerActive:false, isInfiniteTimer:false,
    round:1, usedWords:[], totalWordsGuessed:0, timerInterval:null,
    wordsCache:[], activeTab:'standard'
};
```

There is no reactive layer — mutate `G`, then call the matching `render*` / `update*`
function by hand. Nothing is persisted; a page reload resets the game.

Two module-level constants drive the setup UI:

- `MODES` — 24 game modes, each `{id, name, emoji, cat}`. `id` **must** equal the
  `category` value in the Supabase `words` table.
- `CATEGORIES` — the three tabs: `enfants` (kids), `standard`, `expert` (adult).
  A mode's `cat` field assigns it to a tab.

Adding a game mode = append one entry to `MODES` **and** insert rows with the matching
`category` in Supabase. Nothing else in the code needs to change.

### Backend (Supabase)

The only network dependency. Constants at the top of the script:

```js
const SUPABASE_URL = 'https://bnbnqokqgxqvnygrrmiz.supabase.co';
const SUPABASE_KEY = '<anon key>';
```

`fetchWords(cat, lim)` hits the PostgREST endpoint directly with `fetch` — there is no
Supabase JS client:

```
GET {SUPABASE_URL}/rest/v1/words?category=eq.{cat}&select=*&limit={lim}
Headers: apikey, Authorization: Bearer <key>
```

Expected `words` table shape:

| Column | Type | Notes |
| --- | --- | --- |
| `word` | text | The word to guess |
| `category` | text | Matches a `MODES[].id` |
| `hints` | text[] | Rendered as `.hint-badge` chips |
| `forbidden` | text[] | Optional; Taboo-style banned words |

If a row has a non-empty `forbidden`, the card shows the 🚫 forbidden label and the
forbidden badges **instead of** the hints. That is how the `mots_interdits` (Taboo)
mode works — the mode is not special-cased in code, it just has rows with `forbidden`
populated.

`fetchWords` never throws: on failure it toasts an error and returns `[]`.

The embedded key is the Supabase **anon/public** key and is meant to be client-visible.
Never commit a service-role key. Any real access control must be Row Level Security on
the Supabase side.

### Game flow

`startGame()` → validate ≥2 non-empty players → reset `G` → `showScreen('playing')`
→ `await showCountdown()` → `loadWords()` → `getNewWord()` → `renderPlayersGrid()`.

- `loadWords()` fetches up to 100 words for the current mode and shuffles the cache.
- `getNewWord()` picks a random unused word (tracked in `G.usedWords`). If the cache is
  exhausted it refetches once; if still empty it toasts and bails to the scores screen
  — that guard exists to prevent an infinite loop, **do not remove it**.
- `scorePoint(player)` increments the score, shows the `+1` popup, re-renders, and
  advances.
- `nextWord()` stops the timer and advances; when `currentWordIndex` reaches
  `wordsPerRound` it fires confetti and shows the scores screen.
- `continueGame()` increments the round and replays the countdown, reusing the existing
  word cache and scores. `newGame()` resets everything back to setup.

### Timer

Rendered as an SVG ring (`r=52`, `TIMER_CIRCUMFERENCE = 2πr`), animated via
`strokeDashoffset` in `updateTimerCircle()`. Color states: normal → `warning`
(ratio ≤ 0.35) → `critical` (≤ 10s left).

Range is 15–300 s in 15 s steps. When `G.isInfiniteTimer` is true, `startTimer`,
`toggleTimer`, and `adjustTimer` all no-op early and the display shows `∞` — check that
flag first in any new timer code.

### UI effects layer

Self-contained helpers, safe to reuse: `showToast(msg, type, duration)` (replaces
native `alert()` — do not reintroduce `alert`), `showCountdown()` (returns a Promise,
`await` it), `launchConfetti(duration)` (canvas particles on `#confettiCanvas`),
`showScorePopup()`, `initRipple()` (one delegated click listener that adds a ripple to
any `.btn`).

## Conventions

- **Language**: all user-facing strings are **French**. Code identifiers, comments, and
  commit bodies are a French/English mix — match the surrounding code. `<html lang="fr">`.
- **Section banners**: JS uses full-width `═` banner comments; CSS uses
  `/* ── Name ── */`. Keep the style when adding a section.
- **Event handlers**: inline `onclick="..."` attributes in HTML strings, with functions
  declared as globals in the script. This is intentional for a single-file app — do not
  refactor to `addEventListener` wholesale.
- **Rendering**: template literals assigned to `innerHTML`. Player names are interpolated
  into markup and into `onclick` arguments (only apostrophes are escaped), so any new
  interpolation of user input needs the same or better escaping.
- **CSS**: design tokens are CSS custom properties on `:root` (`--gold`, `--radius`,
  `--transition`, …). Use the tokens rather than new hardcoded values. The aesthetic is
  glassmorphism — translucent cards, `backdrop-filter: blur()`, animated gradient
  backgrounds, `-webkit-` prefixes for iOS Safari.
- **Mobile-first**: `max-width: 420px` container, tap targets sized for touch,
  `-webkit-tap-highlight-color: transparent`, zoom disabled.
- **Formatting**: 4-space indent, single quotes in JS, compact one-line CSS rules.

## Known rough edges

Existing quirks worth knowing before touching nearby code (fix them if the task calls
for it; they are not urgent on their own):

- `selectMode()` relies on the implicit global `event` object to find the clicked
  element rather than taking it as a parameter.
- `switchTab()` matches tabs by comparing `textContent` to the category label.
- `removePlayer()` attaches an `animationend` listener without removing it.
- `showScorePopup(playerName)` ignores its argument and always renders `+1` centered.
- `updatePlayerName` fires on `change`, not `input`, so a name typed but not blurred
  before pressing "Lancer la partie" may be dropped.

## Git workflow

- Default branch: `main`. Remote: `Kantra-droid/devine-moi-pro`.
- Commit subjects follow `vX.Y - short summary`, with a bulleted French body listing
  features and fixes. Since a release is a single file, bump the `<span class="version">`
  badge in `index.html` alongside a version-numbered commit.
- Every change touches `index.html`, so keep diffs tightly scoped — avoid incidental
  reformatting that buries the real change.
