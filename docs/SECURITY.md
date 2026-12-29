# Security

This describes how the program limits what agents can do. It has not been audited by anyone outside the project.

## Boundaries

| Boundary | How it is enforced |
| --- | --- |
| Dashboard access | Listens on `127.0.0.1` only, checks host and origin, and needs a passphrase created for each session |
| Project files | Agents never open files. The host refuses paths outside the project, links, hidden files and names that look like secrets |
| Credentials | A text file with a recognizable credential is withheld. Email addresses and user paths are removed from project text before a call |
| Agent code | Runs in a Windows AppContainer without network or access to the owner's files, with memory and time limits |
| Packages | Downloaded by the host from public registries with matching checksums, after approval or with full autonomy, and checked for malware before use |
| Plugins | **No boundary.** MCP plugins run with your own Windows rights. Only tools you ticked, or plugins agents added with full autonomy, are used. A tool whose description changes is refused |
| Saving changes | Needs the owner, or the orchestrator in auto mode. Tests must pass first, and changes can be undone |
| Websites | Web text is marked as untrusted. Interactive pages are rebuilt without scripts, and sending a form always asks the owner |
| Ending access | Stop, lock and expiry end running calls, experiments and interactions |

Agents have no built-in way to sign in to sites or buy anything, and they cannot change their own permissions. A plugin could do more.

## Full autonomy

Full autonomy is a switch per project and off by default. Agents then add plugins and packages without asking. Fixed rules check each download, not a model:

1. The exact version is looked up in the public OSV malware list. If the list cannot be reached, nothing is downloaded.
2. The files are unpacked without running them and matched with GuardDog rules. A high risk score blocks, except for well-known packages whose release is at least seven days old.
3. Windows Defender scans the files if it is available.

This finds known and suspicious software. It does not find new malware that looks harmless, and it does not stop an agent that makes a mistake or is tricked by a web page. **A plugin can read, change, delete or send any file you can, and undo does not cover that.** Use it on a computer and with projects where you accept this.

## Known limits

- Files that agents read are sent to the model providers you approve. Do not use this with material you may not share with them.
- Secrets are recognized by pattern. An unusual one can be missed. Binary data files are not scanned.
- Text in a file or on a page can still mislead a model. The boundaries limit the effect, not the misunderstanding.
- With web access on, agents are told not to put private text in a search. That is an instruction, not a filter.
- In auto mode a model approves changes and packages. Packages a project needs run in the sandbox. Keep your project under version control.
- The sandbox depends on Windows AppContainer. Other programs running as the same Windows user are trusted.

Please report a security problem privately through the repository's **Security** tab if it is available, and not in a public issue.
