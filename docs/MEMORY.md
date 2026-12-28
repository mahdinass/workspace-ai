# Memory

Agents can recall earlier reviewed answers from the same project. Keyword search works without any setup.

An optional local index adds search by meaning. It uses [Hindsight](https://github.com/vectorize-io/hindsight) with PostgreSQL 17, pgvector and two small ONNX models. The index only suggests passages. Text reaches an agent only if it still matches a reviewed answer in the project's own journal.

This part is hard to install and has been set up on one computer only. The pieces are:

1. The Python environment in `memory/`, placed in `%LOCALAPPDATA%\WorkspaceAI\environments\memory`.
2. PostgreSQL 17 binaries with pgvector, in `%LOCALAPPDATA%\Programs\WorkspaceAI\PostgreSQL\17`.
3. `scripts/secure-storage.ps1`, which creates a data folder that only your Windows account can open.
4. `scripts/models.py`, which downloads the two models with pinned checksums.
5. `scripts/database.py bootstrap`, then `start` and `stop`. It listens on `127.0.0.1` only, with random credentials protected by Windows.

Read the scripts before running them.
