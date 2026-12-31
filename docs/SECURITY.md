# Security

This describes how the program limits what agents can do. It has not been audited by anyone outside the project.

## Boundaries

| Boundary | How it is enforced |
| --- | --- |
| Dashboard access | Listens on `127.0.0.1` only, checks host and origin, and needs a passphrase created for each session |
| Project files | Workers in a goal edit a disposable copy, never the project itself. The host refuses paths outside the project, links, hidden files and names that look like secrets |
| Credentials | A text file with a recognizable credential is withheld. Email addresses and user paths are removed from project text before a call |
| Agent code | Checks and experiments run in a Windows AppContainer without network or access to the owner's files, with memory and time limits. Codex and Antigravity run their own commands in the sandbox of their own program, limited to the copy |
| Connected apps | Off by default, per project. Only tools that the service marks as read-only and whose name does not start with a changing verb. The host makes the call. Codex's and Claude Code's own way to apps, plugins and browsers is switched off |
| Agents switching apps on | Off by default, per project. When it is on, agents may read any connected app without asking, except those the owner switched off |
| Keys and sign-ins | Encrypted with Windows DPAPI outside the projects, never sent to a model. Installed plugins run with your rights and could read them |
| Packages | Downloaded by the host from public registries with matching checksums, after approval or with full autonomy, and checked for malware before use |
| Plugins | **No boundary.** MCP plugins run with your own Windows rights. Only tools you ticked, or plugins agents added with full autonomy, are used. A tool whose description changes is refused |
| Saving changes | Needs the owner, or the orchestrator in auto mode. Tests must pass first, and changes can be undone |
| Websites | Web text is marked as untrusted. Interactive pages are rebuilt without scripts, and sending a form always asks the owner |
| Ending access | Stop, lock and expiry end running calls, experiments and interactions |

Agents have no built-in way to sign in to sites or buy anything, and they cannot change their own permissions, apart from switching on apps where you allowed that. A plugin could do more.

## Full autonomy

Full autonomy is a switch per project and off by default. Agents then add plugins and packages without asking. Fixed rules check each download, not a model:

1. The exact version is looked up in the public OSV malware list. If the list cannot be reached, nothing is downloaded.
2. The files are unpacked without running them and matched with GuardDog rules. A high risk score blocks, except for well-known packages whose release is at least seven days old.
3. Windows Defender scans the files if it is available.

This finds known and suspicious software. It does not find new malware that looks harmless, and it does not stop an agent that makes a mistake or is tricked by a web page. **A plugin can read, change, delete or send any file you can, and undo does not cover that.** Use it on a computer and with projects where you accept this.

## Fixed in this version

Earlier versions started Codex with the apps of the signed-in ChatGPT account, installed plugins and a computer control tool available to the model, including tools that send or change things. A use of one was detected and stopped the work, but only once it had started. These features are now switched off for every call. **If you run an earlier version, please update.**

## Known limits

- Files that agents read are sent to the model providers you approve. Do not use this with material you may not share with them.
- Secrets are recognized by pattern. An unusual one can be missed. Binary data files are not scanned.
- What an agent reads in a connected app goes to every model that works in the project. Read-only depends on how the service labels its tools.
- Text in a file, an app or on a page can still mislead a model, and an agent with web access could be tricked into passing on what it read. The boundaries limit the effect, not the misunderstanding.
- With web access on, agents are told not to put private text in a search. That is an instruction, not a filter.
- In auto mode a model approves changes and packages. Packages a project needs run in the sandbox. Keep your project under version control.
- The sandbox depends on Windows AppContainer. Other programs running as the same Windows user are trusted.

Please report a security problem privately through the repository's **Security** tab if it is available, and not in a public issue.
