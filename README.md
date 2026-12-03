# Clicker

[![Tests](https://github.com/spaceorc/clicker/actions/workflows/test.yml/badge.svg?branch=master)](https://github.com/spaceorc/clicker/actions/workflows/test.yml)

LLM-driven browser automation agent. Takes a URL and a goal, then autonomously navigates the page — clicking buttons, filling forms, scrolling, dragging elements — until the goal is achieved.

The agent works by repeatedly taking screenshots, sending them to a vision-capable LLM, and executing whatever action the model decides on. It features intelligent model switching, starting with cheap models (Haiku/Gemini) and automatically upgrading to expensive models (Sonnet) when needed.

## How it works

```
┌──────────────┐     screenshot      ┌───────────┐
│  Playwright  │ ──────────────────► │  Vision   │
│   Browser    │                     │   LLM     │
│              │ ◄────────────────── │           │
└──────────────┘  click/type/scroll  └───────────┘
       │                                   │
       └───── repeat until done ───────────┘
```

1. Opens the target URL in a Playwright-controlled Chromium browser
2. Takes a screenshot with a coordinate grid overlay (for precise click targeting)
3. Sends the screenshot + conversation history to the LLM
4. LLM responds with an observation, reasoning, and an action (click, type, scroll, drag, etc.)
5. Action is executed in the browser
6. Repeat until the LLM reports success or failure

## Installation

### Via Homebrew (recommended)

```bash
brew tap spaceorc/clicker
brew install --HEAD clicker
```

That's it! Playwright browsers will be installed automatically on first run.

### From source

```bash
# Clone repository
git clone https://github.com/spaceorc/clicker.git
cd clicker

# Install dependencies (includes Playwright browsers)
make install
```

## Configuration

Clicker needs API credentials to work. There are several ways to configure them:

### Option 1: Home directory config (recommended for Homebrew)

Create `~/.clicker/config.env`:

```bash
mkdir -p ~/.clicker
cat > ~/.clicker/config.env <<'EOF'
# Google Vertex AI (for Anthropic via Vertex and Gemini)
VERTEX_CREDENTIALS=<base64-encoded-service-account-json>
VERTEX_PROJECT_NAME=my-project
VERTEX_LOCATION=europe-west1  # Claude 5.5 models always go to the global endpoint

# OpenAI (optional)
OPENAI_API_KEY=sk-...
OPENAI_BASE_URL=https://api.openai.com/v1
EOF

chmod 600 ~/.clicker/config.env
```

All clicker data (config, sessions) will be stored in `~/.clicker/`.

### Option 2: XDG config directory

Create `~/.config/clicker/config.env` with the same content as above. This is an alternative for users who prefer XDG directory structure.

### Option 3: Project directory (recommended for source)

Create `.env` in your working directory:

```bash
cp .env.example .env
# Edit .env with your credentials
```

### Option 4: Environment variables

Export variables in your shell (`~/.zshrc` or `~/.bashrc`):

```bash
export VERTEX_CREDENTIALS="<base64-encoded-service-account-json>"
export VERTEX_PROJECT_NAME="my-project"
export VERTEX_LOCATION="europe-west1"

# OpenAI (optional)
export OPENAI_API_KEY="sk-..."
export OPENAI_BASE_URL="https://api.openai.com/v1"
```

**Config priority:** Clicker searches in this order:
1. `~/.clicker/config.env`
2. `~/.config/clicker/config.env`
3. `./.env` (current directory)
4. Environment variables

## Usage

### Commands

```bash
# Run a new automation task
clicker run <url> <scenario> [options]

# Resume a session
clicker resume <session_id>
clicker resume --last

# List all sessions
clicker list

# Show session details
clicker show <session_id>
clicker show --last
clicker show <session_id> --full  # Include full conversation
```

### Examples

```bash
# Basic run (headless)
clicker run "https://example.com" "Click the 'More information' link"

# Visible browser
clicker run "https://example.com" "Click the link" --no-headless

# With manual login pause (for sites requiring authentication)
clicker run "https://myapp.com" "Navigate to settings" --pause --no-headless

# Using specific models
clicker run "https://example.com" "Click the link" \
  --model anthropic_vertex/claude-haiku-5-5 \
  --fallback-model anthropic_vertex/claude-sonnet-5-5

# Named session
clicker run "https://example.com" "Complete task" --session my-experiment

# Persistent sessions (save cookies between runs)
clicker run "https://myapp.com" "Login and navigate" --pause --user-data-dir ./my-profile
# After manual login, cookies are saved to ./my-profile/
# Future runs use the same profile (no re-login needed):
clicker run "https://myapp.com" "Check dashboard" --user-data-dir ./my-profile

# Resume a session (after crash or Ctrl+C)
clicker resume --last                     # Resume last session
clicker resume 2026-02-13_14-30-00        # Resume specific session
clicker resume my-experiment              # Resume named session

# View sessions
clicker list                              # List all sessions with status
clicker show --last                       # Show last session details
clicker show 2026-02-13_14-30-00          # Show specific session
clicker show my-experiment --full         # Show with full conversation

# Cost of recent sessions with a running total
clicker cost                              # 20 most recently active sessions
clicker cost -n 0 --match astute          # All sessions whose URL/scenario/name contains "astute"
make cost LIMIT=10 MATCH=astute
```

### CLI options for `run` command

| Flag | Description |
|------|-------------|
| `--model provider/model` | Primary LLM to use (default: `anthropic_vertex/claude-haiku-5-5`) |
| `--fallback-model provider/model` | Fallback LLM for stuck situations or critical tasks (default: `anthropic_vertex/claude-sonnet-5-5`) |
| `--session NAME` | Named session (saved in sessions/<name>). If exists, resumes it. If not, creates new session with this name. |
| `--no-headless` | Show the browser window |
| `--pause` | Pause after page load for manual login, press Enter to start |
| `--max-steps N` | Limit agent steps (default: 0 = unlimited) |
| `--timeout MINUTES` | Total time limit for the agent (default: 30, 0 = unlimited). Time spent in `--pause` is not counted. Also accepted by `resume` to override the session's limit; time already spent in the session counts toward it. |
| `--user-data-dir DIR` | Browser profile directory (preserves cookies/sessions between runs) |
| `-v` | Verbose (DEBUG) console logging |

**Note:** See [docs/PERSISTENT_SESSION.md](docs/PERSISTENT_SESSION.md) for detailed guide on using persistent browser profiles.

### Supported LLM providers

| Provider | Model spec example | Cost (input/output per 1M tokens) |
|----------|-------------------|----------------------------------|
| Anthropic (via Vertex AI) | `anthropic_vertex/claude-haiku-5-5` | $0.10 / $0.50 |
| Anthropic (via Vertex AI) | `anthropic_vertex/claude-sonnet-5-5` | $2 / $10 |
| Google Gemini (via Vertex AI) | `google_vertex/gemini-2.5-flash-lite` | $0.10 / $0.40 |
| Google Gemini (via Vertex AI) | `google_vertex/gemini-2.5-flash` | $0.30 / $1.20 |
| OpenAI | `openai/gpt-4o` | $2.50 / $10 |

**Recommended setup for cost optimization:**
- Primary: `anthropic_vertex/claude-haiku-5-5` (cheap, good quality)
- Fallback: `anthropic_vertex/claude-sonnet-5-5` (expensive, excellent reasoning)

This configuration starts cheap and only uses expensive models when truly needed.

## Session persistence

Each run creates a directory under `sessions/`:

```
sessions/
  2026-02-13_14-43-15/
    log.txt                 # Full debug log
    session.json            # Session state (for resume)
    screenshots/
      step_001.png          # Screenshot with coordinate grid
      step_002.png
      ...
```

Sessions can be resumed after crashes or interruption (Ctrl+C) using `--last-session` or `--session <name>`.

## Model switching behavior

### Automatic fallback (stuck detection)
When the same screenshot appears 5+ times, the system:
1. Issues first warning → switches to fallback model
2. Compresses old conversation history using LLM summarization
3. Continues with fallback model trying to get unstuck
4. Switches back to primary model when screenshot changes (progress made)

### Smart mode (critical tasks)
The model can switch to the expensive model by setting `switch_model: "smart"`. Use cases:
- Answering test questions or solving complex problems (math, logic, comprehension)
- After multiple failures requiring better reasoning
- Deep understanding tasks (quiz content, complex forms)
- When test progress indicators are visible ("Question 5 of 20", "75% complete")

Smart mode stays on (and survives resume) until the model switches back with `switch_model: "fast"`, e.g. when the critical part is over and the remaining steps are routine. Each step tells the model which one is active. `"fast"` also ends a stuck-detection fallback early.

## Available actions

The LLM can choose from these actions at each step:

- **click** / **double_click** — click at (x, y) coordinates
- **type** — type text into the focused element
- **press_key** — press a keyboard key or combination (Enter, Tab, Escape, Control+a, etc.); an unknown key is reported back to the LLM instead of stopping the run
- **scroll** — scroll at a position with delta
- **drag** — drag and drop between two coordinates
- **wait** — wait for a specified duration
- **switch_page** — switch to another open tab/popup/window (the list of open pages is shown to the LLM at each step; new pages don't become active automatically)
- **go_back** — go back to the previous page in the active tab's history (browser shortcuts like Alt+ArrowLeft don't navigate in Playwright)
- **done** — report success
- **fail** — report failure

## Smart features

- **Intelligent model switching** — Starts with cheap models (Haiku $1/$5, Gemini $0.10-$0.40 per 1M tokens). Automatically switches to expensive model (Sonnet $3/$15) when:
  - Agent gets stuck (same screenshot 5+ times)
  - Model requests upgrade for critical tasks (test questions, complex reasoning)
  - Automatically switches back to cheap model when unstuck (unless smart mode was explicitly requested)
- **Cost tracking** — Real-time token usage and cost estimates displayed per step and in final summary, with per-model breakdown when multiple models are used
- **Session persistence** — Sessions are saved after each step and can be resumed after crashes or interruption
- **Stuck detection** — If the same screenshot appears 5+ times, the agent gets escalating warnings. After 3 warnings on the same screen, it's force-stopped.
- **Conversation compression** — When context grows beyond 150 messages (or during model switch), older messages are summarized by the LLM to stay within context limits
- **Global timeout** — 30-minute hard limit per run
- **Prompt caching** — Anthropic models use prompt caching to reduce costs (10% read cost, 1.25x write cost)

## Testing

```bash
# Install test dependencies
uv sync --dev

# Run unit tests only (fast, no API calls)
make test

# Run integration tests (slow, makes real LLM API calls, ~$0.20)
make test-integration
```

See [tests/README.md](tests/README.md) for more details on the test suite.
