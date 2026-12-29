# Workspace AI

A local Windows dashboard where a team of AI agents plans, does, tests and reviews one goal for a project, or where ChatGPT, Claude and Gemini discuss an idea with you. It uses the Claude Code, Codex and Antigravity subscriptions you already have.

You choose a project and type what you want. An orchestrator splits the work, sends each part to a suitable model, and an independent reviewer checks the result before you see it. Agents propose file changes and run code only in a sandbox. The host program, not the agents, decides what reaches your disk.

![A finished goal with the decisions the orchestrator made and a map of the agents](docs/images/decisions.png)

*Offline test run with scripted model replies.*

## What it does

- **One prompt to a reviewed answer.** Planning, parallel work, revision and review run as a LangGraph workflow with SQLite checkpoints. A goal can continue after a crash, a dropped connection or a used-up allowance.
- **Three providers, one team.** Each step goes to an approved model that fits its difficulty. Planning gets a strong model, reading gets a cheap one. The reviewer works independently of the author.
- **Works on real project files.** Agents search and read the project through the host, edit in a draft, and run tests and Python experiments in a Windows AppContainer without network access.
- **Auto mode.** For long changes a cheap reader model summarizes the difference and the orchestrator approves, sends back or declines. Every decision is shown with its reason, and saved changes can be undone.
- **Discussion room.** Each chat is a goal or a discussion. In a discussion the three models answer each other by name and you can join in at any time. A model can start helpers that research on the web or think longer. Longer talks end with a short conclusion, and a plan from the talk can start as a goal.
- **Full autonomy, if you want it.** Agents can find, install and use public MCP plugins and packages without asking. Every download is first checked against the [OSV](https://osv.dev) malware list, with the rules of [GuardDog](https://github.com/DataDog/guarddog), and with Windows Defender when it is available. It is off by default. Read [Security](docs/SECURITY.md) before you turn it on.
- **Numbers from real runs.** A result file must match the output of an experiment that ran. A retyped version is refused.
- **Visible work.** A live map shows who is doing what and how many tokens each agent used.

![A discussion that ended with a conclusion](docs/images/discussion.png)

*Offline test run with scripted replies.*

## How it works

```mermaid
flowchart LR
    You -->|goal| Host
    Host --> Orchestrator
    Orchestrator --> Workers
    Workers -->|proposed changes| Sandbox[Sandbox: tests and experiments]
    Sandbox --> Reader
    Reader -->|summary| Orchestrator
    Orchestrator -->|approved| Files[Project files, with undo]
    Workers --> Reviewer
    Reviewer -->|disputed| Orchestrator
    Reviewer -->|supported| You
```

Models are called as one-shot processes through each provider's own command line tool. They get text and return text. Reading files, writing files, running code and downloading packages are done by the host after its own checks. See [Architecture](docs/ARCHITECTURE.md) and [Security](docs/SECURITY.md).

## What is proven, and what is not

This is a working prototype that has been used by one person on one Windows 11 laptop.

| | Evidence |
| --- | --- |
| Automated tests | 601 offline tests. Models are scripted. The sandbox and browser tests use the real Windows AppContainer and Microsoft Edge. |
| Research goal with real models | One reviewed comparison of three machine learning libraries from web sources, in 17 minutes. |
| Coding goal with real models | One small Python benchmark on a public dataset: code, tests, experiments and report, ending in a reviewed answer. It took 112 minutes including waiting, 38 model calls and about 570,000 new tokens. The run also exposed several bugs, which were fixed along the way. |
| Repair goal in auto mode | A follow-up that corrected one results file took 15 minutes, 12 calls and about 104,000 new tokens, without questions during the run. An earlier attempt was stopped because a bug in this program broke package installation. |
| Second coding goal, without Claude | A similar small benchmark with Codex and Gemini in auto mode: 65 minutes, 45 calls, ending in a reviewed answer. 14 of the calls were wasted on refused replies and needless rounds. The causes found are fixed, but no real goal has run since. |
| Discussions with real models | Three short ones. In the latest, a helper found and installed a public arXiv plugin by itself, two helpers searched papers with it, and the talk ended with a conclusion: four messages in about 10 minutes, with about 149,000 tokens reported (82,000 of them cached), not counting all of Gemini's use. |
| Changed since then, tested offline only | Python plugins with common dependencies could not be installed, helpers' findings reached only the model that asked, and subscription checks before each call took longer. The automatic fact check at the end of a discussion has not run with real models either. |
| Not proven | Goals that use plugins, large codebases, days of continuous work, other computers, and answer quality compared with using one assistant directly. There is no benchmark for that yet. |

Known weak points: token use per goal is high, and prompts resend much of the same context. Changes meant to reduce this have not yet shown a saving in a real goal.

## Try the demo

The demo uses invented projects and scripted replies. It needs no account and calls no model.

You need Windows 11 (64-bit), [Git](https://git-scm.com/), and [uv](https://docs.astral.sh/uv/). In PowerShell:

```powershell
uv sync --locked
uv run python scripts/demo.py
```

Paste the passphrase it prints into the page that opens. Type any goal, approve it, and watch the agents work on the map. The answer is always about the same invented field notes, whatever you ask.

## Use it with your own subscriptions

1. Install and sign in to at least one of [Claude Code](https://code.claude.com/docs), [Codex CLI](https://github.com/openai/codex) (through npm) or Antigravity CLI. A second provider lets another company's model do the review.
2. Create the local workspace and find the tools. This contacts no provider.

   ```powershell
   uv run python scripts/setup.py
   ```

3. Start the dashboard, create a project and type a goal. The approval screen shows what agents may do before anything starts.

   ```powershell
   uv run python scripts/start.py
   ```

Goals use your subscription allowance. Check that your provider's terms allow the way you use it. Start with a project that contains nothing private, because the text agents read is sent to the providers you approve.

Optional parts:

- **Clicking through websites and Tkinter apps** needs Node.js, Microsoft Edge and the pinned Playwright MCP. Copy `browser/package.json` and `browser/package-lock.json` to `%LOCALAPPDATA%\WorkspaceAI\environments\browser` and run `npm ci --ignore-scripts` there.
- **Semantic memory** needs a local PostgreSQL. See [Memory](docs/MEMORY.md). Without it, earlier answers are found by keywords.

## Tests

```powershell
uv run python scripts/check.py
```

No test contacts a model provider. The tests that open Microsoft Edge are skipped when the optional browser part is not installed.

## Code guide

| Path | Purpose |
| --- | --- |
| `src/workspace_ai/control.py`, `goals.py`, `graph.py` | Running a goal: calls, waiting, retries, checkpoints |
| `src/workspace_ai/auto.py` | Decisions in auto mode |
| `src/workspace_ai/rooms.py`, `links.py` | Discussions, helpers, conclusions and link checks |
| `src/workspace_ai/plugins.py`, `plugin_install.py`, `scan.py` | MCP plugins and the check of every download |
| `src/workspace_ai/implementation.py`, `windows_box.py` | Drafts, checks, experiments and the sandbox |
| `src/workspace_ai/project_view.py`, `project_recall.py` | What agents can see and remember |
| `src/workspace_ai/providers.py`, `adapters.py`, `routing.py` | Provider tools and model choice |
| `src/workspace_ai/dashboard_authority.py`, `approvals.py` | Permissions |
| `src/workspace_ai/workspace.*` | Dashboard, in plain JavaScript without a build step |
| `tests/` | Offline tests |

## About

Built by [Mahdi Nasser](https://github.com/mahdinass) with extensive use of AI coding agents (Claude Code and Codex).

Licensed under the [Apache License 2.0](LICENSE). `src/workspace_ai/guarddog/` contains rules and scoring from GuardDog by Datadog, under its own [license](src/workspace_ai/guarddog/LICENSE) and [notice](src/workspace_ai/guarddog/NOTICE).

Claude, Codex, Gemini and Antigravity are products of their owners. This project is independent and not endorsed by them.
