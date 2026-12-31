# Architecture

One Python process runs everything: a FastAPI server on `127.0.0.1`, the controller, a LangGraph workflow and a SQLite journal. The dashboard is plain HTML, CSS and JavaScript.

## A goal from start to finish

1. **Approval.** The owner approves a scope: which models, whether agents may read the project, change files, run experiments or use the web, and whether auto mode is on. The grant is tied to the project settings and the signed-in accounts.
2. **Plan.** The orchestrator returns a plan as structured data. The host checks it. A large goal can have up to 12 milestones, each planned and reviewed separately.
3. **Work.** Ready assignments run in parallel within the limits for memory and calls. Every reply must match a response contract. A malformed reply is corrected or sent back with the reason.
4. **Tools.** A worker edits a private copy of the project with its own app's tools. For everything else an agent returns a request: look at files, run an experiment, search or use a tool of a connected app, or use a page. The host carries it out and puts the outcome in the next prompt.
5. **Review.** A reviewer sees the exact differences, experiment records and evidence, not only the author's description. A disputed point starts a new round. Finished work can be reused without another call.
6. **Answer.** The reviewed answer and every step stay in the local journal.

## A discussion

A chat can be a discussion instead of a goal. One model speaks at a time, using a small model at medium effort, and names who should answer. A model that needs facts asks for a helper, which gets up to six calls and may use the web, project files and connected plugins within what the owner allowed. After three or more messages, a stronger model writes a conclusion. If no helper ran and the web is allowed, one checks the leading idea first. Addresses named in these answers are tried once, and missing pages are marked. A discussion does not edit project files itself. Plugins are programs of their own and are not limited this way.

## Main ideas

- **The host acts.** Provider tools run as one-shot processes with their own tools off. The exceptions are web search and page reading when the owner allows the web, and file and command tools for a worker inside its private copy.
- **Everything is journaled.** Each call is claimed in the database before it starts. After a crash the host knows which calls finished, and continues from the last completed step.
- **Waiting is normal.** Low memory, a used-up allowance and a lost connection pause a goal. Each wait keeps checking that access is still valid.
- **Context is budgeted.** Every role has a limit. Agents get a project map and the passages that match their assignment, and can ask to open more. Parts that change come last, so a provider can reuse the beginning.
- **Routing.** Each step is matched to a model tier by role and difficulty. The project's own history can shift the choice between similar models.

## File changes and experiments

Each worker gets a disposable copy of the project. The host compares it with the project afterwards and stages only the differences. It then builds a clean copy in a Windows AppContainer, applies them there, installs approved packages from checked downloads, and runs the tests. Only a passing batch can be offered for approval. In auto mode, `auto.py` asks a reader model for a summary of a long change and then asks the orchestrator for a decision. If any part could not be read, the owner is asked.

Before a file is replaced, the host checks that it has not changed in the meantime and keeps the old version for **Undo**. If a write fails, earlier ones are rolled back.

Experiments run in the same sandbox without network, for up to 120 minutes. A result file enters the project only as the exact file the run produced.

## Connected apps and programs

The installed Codex and Claude Code programs hold the owner's sign-ins and can list and run app tools without a model. The host uses them that way, so every model can use an app through the host. An agent is shown at most eight tools that fit its question and can search the rest.

Instead of one call per tool, an agent can send a short Python program. It runs in an AppContainer without internet, accounts or project files, for up to four minutes and 30 calls. Each call leaves the box as a file, the host checks and runs it like a single call, and only what the program prints goes back to the model.

## Browser and desktop interaction

This is an optional part. Pages are downloaded by the host, rebuilt as inert markup and shown in an offline Edge through Playwright MCP. Page scripts never run. A project's Tkinter app can be operated on a private Windows desktop inside the sandbox. No input is sent to the owner's own windows.
