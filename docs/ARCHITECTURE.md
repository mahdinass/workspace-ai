# Architecture

One Python process runs everything: a FastAPI server on `127.0.0.1`, the controller, a LangGraph workflow and a SQLite journal. The dashboard is plain HTML, CSS and JavaScript.

## A goal from start to finish

1. **Approval.** The owner approves a scope: which models, whether agents may read the project, change files, run experiments or use the web, and whether auto mode is on. The grant is tied to the project settings and the signed-in accounts.
2. **Plan.** The orchestrator returns a plan as structured data. The host checks it. A large goal can have up to 12 milestones, each planned and reviewed separately.
3. **Work.** Ready assignments run in parallel within the limits for memory and calls. Every reply must match a response contract. A malformed reply is corrected or sent back with the reason.
4. **Tools.** An agent asks for something by returning a request: look at files, stage changes, run an experiment, or use a page or app. The host carries it out and puts the outcome in the next prompt.
5. **Review.** A reviewer sees the exact differences, experiment records and evidence, not only the author's description. A disputed point starts a new round. Finished work can be reused without another call.
6. **Answer.** The reviewed answer and every step stay in the local journal.

## A discussion

A chat can be a discussion instead of a goal. One model speaks at a time, using a small model at medium effort, and names who should answer. A model that needs facts asks for a helper, which gets up to six calls and may use the web, project files and connected plugins within what the owner allowed. After three or more messages, a stronger model writes a conclusion. If no helper ran and the web is allowed, one checks the leading idea first. Addresses named in these answers are tried once, and missing pages are marked. A discussion does not edit project files itself. Plugins are programs of their own and are not limited this way.

## Main ideas

- **Models return text, the host acts.** Provider tools run as one-shot processes with their own tools off, except web search and page reading when the owner allows the web.
- **Everything is journaled.** Each call is claimed in the database before it starts. After a crash the host knows which calls finished, and continues from the last completed step.
- **Waiting is normal.** Low memory, a used-up allowance and a lost connection pause a goal. Each wait keeps checking that access is still valid.
- **Context is budgeted.** Every role has a limit. Agents get a project map and the passages that match their assignment, and can ask to open more. Parts that change come last, so a provider can reuse the beginning.
- **Routing.** Each step is matched to a model tier by role and difficulty. The project's own history can shift the choice between similar models.

## File changes and experiments

Agents work on a draft. The host copies the project into a Windows AppContainer, applies the draft there, installs approved packages from checked downloads, and runs the tests. Only a passing batch can be offered for approval. In auto mode, `auto.py` asks a reader model for a summary of a long change and then asks the orchestrator for a decision. If any part could not be read, the owner is asked.

Before a file is replaced, the host checks that it has not changed in the meantime and keeps the old version for **Undo**. If a write fails, earlier ones are rolled back.

Experiments run in the same sandbox without network, for up to 120 minutes. A result file enters the project only as the exact file the run produced.

## Browser and desktop interaction

This is an optional part. Pages are downloaded by the host, rebuilt as inert markup and shown in an offline Edge through Playwright MCP. Page scripts never run. A project's Tkinter app can be operated on a private Windows desktop inside the sandbox. No input is sent to the owner's own windows.
