# Security

This describes how the program limits what agents can do. It has not been audited by anyone outside the project.

## Boundaries

| Boundary | How it is enforced |
| --- | --- |
| Dashboard access | Listens on `127.0.0.1` only, checks host and origin, and needs a passphrase created for each session |
| Project files | Agents never open files. The host refuses paths outside the project, links, hidden files and names that look like secrets |
| Credentials | A text file with a recognizable credential is withheld. Email addresses and user paths are removed from project text before a call |
| Agent code | Runs in a Windows AppContainer without network or access to the owner's files, with memory and time limits |
| Packages | Downloaded by the host from public registries with matching checksums, after approval |
| Saving changes | Needs the owner, or the orchestrator in auto mode. Tests must pass first, and changes can be undone |
| Websites | Web text is marked as untrusted. Interactive pages are rebuilt without scripts, and sending a form always asks the owner |
| Ending access | Stop, lock and expiry end running calls, experiments and interactions |

Agents cannot sign in to sites, buy anything or change their own permissions.

## Known limits

- Files that agents read are sent to the model providers you approve. Do not use this with material you may not share with them.
- Secrets are recognized by pattern. An unusual one can be missed. Binary data files are not scanned.
- Text in a file or on a page can still mislead a model. The boundaries limit the effect, not the misunderstanding.
- With web access on, agents are told not to put private text in a search. That is an instruction, not a filter.
- In auto mode a model approves changes and packages. Package code is not inspected and runs in the sandbox. Keep your project under version control.
- The sandbox depends on Windows AppContainer. Other programs running as the same Windows user are trusted.

Please report a security problem privately through the repository's **Security** tab if it is available, and not in a public issue.
