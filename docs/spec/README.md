# slskd-mcp v1 spec

slskd-mcp is an MCP server that an AI client drives to find and download Releases through slskd, tag them from MusicBrainz, raise **Flags** for manual curation, and place them in a **Ready folder** for the user to move into their **Library**.

This folder is the source of truth for v1. It says **what** to build. The **why** lives in the decision tickets of the [Wayfinder map](https://github.com/xandreiAThome/slskd-mcp/issues/1) and in the [ADRs](../adr/), which each section links to. Use the vocabulary in [`GLOSSARY.md`](../../GLOSSARY.md); capitalised terms (Release, Candidate, Download, Flag…) mean exactly what it says.

Implementation is tracked as sub-issues of the v1 tracking issue. Each ticket links to the spec files it implements, so read this README plus those files, not the whole folder.

## Index

| File | Covers |
|---|---|
| [`config.md`](config.md) | Config file, secrets, paths, validation, reload, `slskd-mcp setup` |
| [`tools.md`](tools.md) | The 7 MCP tools, the choice protocol, rules shared by every tool |
| [`request-flow.md`](request-flow.md) | Resolving a request in MusicBrainz, searching Soulseek, ranking Candidates |
| [`downloads.md`](downloads.md) | Queueing, the status check, completion, failures, stalls, cancel |
| [`filing.md`](filing.md) | Embedded beets, tagging, naming into the Ready folder |
| [`genres.md`](genres.md) | Specific genre sources and the thin-genre Flag |
| [`duplicates.md`](duplicates.md) | The OpenSubsonic Library index and duplicate checks |
| [`state.md`](state.md) | `state.db`, Flags, Unavailables, Download records, retry and clearing |
| [`health-check.md`](health-check.md) | `check_setup` and its probes |
| [`external-apis.md`](external-apis.md) | slskd, MusicBrainz, Discogs and OpenSubsonic clients |
| [`releases.md`](releases.md) | Versions, changelog, publishing to PyPI, upgrades and downgrades |
| [`out-of-scope.md`](out-of-scope.md) | What v1 deliberately leaves out |
| [`verify.md`](verify.md) | Facts to check while building |

## Purpose

- A personal tool first, open-sourced later. Anything personal (quality preferences, paths) is **config**, not code.
- **In-process background poller, no external daemon.** The server provides tools that the AI client coordinates during a conversation, plus a zero-idle-cost in-process background poller tied to the MCP server lifespan that automatically retries, falls back, and files active Downloads ([ADR 0005](../adr/0005-in-process-download-poller.md)). It sleeps on an `asyncio.Event` when idle and terminates cleanly when the client closes.
- **MusicBrainz first.** A wanted Release or Track is resolved in MusicBrainz before Soulseek is searched. Discogs (optional) only shows that it exists elsewhere.
- **Storage-agnostic.** The Staging folder and the Ready folder are ordinary paths on the MCP host (local disk, NFS, SMB…). slskd is reached only over HTTP and can run anywhere. The Library is read-only to slskd-mcp via the OpenSubsonic server ([ADR 0004](../adr/0004-tag-into-ready-folder.md)).
- **Questions go through chat.** Tools return choices; the model asks the user. No MCP elicitation.

## Architecture

```
AI client ──stdio──▶ slskd-mcp ──HTTP──▶ slskd (search, download into Staging)
                         │      ──HTTP──▶ MusicBrainz (resolve, tracklists, genres)
                         │      ──HTTP──▶ Discogs (optional: exists elsewhere, genres)
                         │      ──HTTP──▶ OpenSubsonic server (Library index, read-only)
                         ├── embedded beets (tag + move Staging → Ready folder)
                         └── data folder: state.db, beets config
```

- **Python with embedded beets** ([ADR 0001](../adr/0001-python-with-embedded-beets.md)). beets is pinned to one minor version and every beets call lives in one module.
- **An OpenSubsonic server is required** as the read-only Library index ([ADR 0002](../adr/0002-opensubsonic-server-as-library-index.md)).
- **Release metadata comes from our own MusicBrainz client**, not beets' `musicbrainz` plugin ([ADR 0003](../adr/0003-release-metadata-from-our-own-musicbrainz-client.md)).
- **MCP over stdio only.** The client launches the server on the machine where the Library and Staging folder are mounted. Streamable HTTP can be added later without changing the design.
- Distributed on PyPI; installed with `uvx slskd-mcp` (or `uv tool` / `pipx`). Releases and upgrades: [`releases.md`](releases.md).

### Module boundaries

Packages, their interfaces, dependency rules and test layout are in [`docs/code-organization.md`](../code-organization.md).

## Scaffolding

- **Python ≥ 3.12**, `uv`, `src/slskd_mcp/` layout, entry point `slskd-mcp` (no arguments = stdio server; `setup` subcommand).
- **MCP:** the official `mcp` Python SDK (`MCPServer`, named FastMCP before mcp 2.x).
- **HTTP:** `httpx` for every external client (small clients of our own; no third-party slskd library, since none supports batches).
- **beets:** `beets==2.14.*` (see [`verify.md`](verify.md)).
- **State:** SQLAlchemy 2.0 with typed `Mapped[]` models, and Alembic migrations applied automatically at server start.
- **Config:** `tomllib` to read, `tomlkit` to write (setup and `preview_layout` only), `platformdirs` for locations.
- **Quality:** `pytest`, `ruff` (lint and format), `pyright` (strict on `src/`), `import-linter` (dependency direction, see [`docs/code-organization.md`](../code-organization.md)).
- **CI:** GitHub Actions runs ruff, pyright, import-linter and pytest on every push and PR, plus an Alembic check: upgrade from empty, and from the previous revision.

## Testing

- No live network calls in CI. Each external client is tested against recorded JSON fixtures or an in-process fake server; everything above the clients is tested against fakes of the client modules.
- beets runs for real, against temporary folders with small generated audio files.
- `state.db` tests run against a real SQLite file in a temporary folder.
- Tool-level tests drive the MCP server in process and assert on `structuredContent`.
- An end-to-end smoke test against a real slskd, MusicBrainz, Navidrome and NFS mount is a manual checklist, not CI.

## Build order

Vertical slices, each demoable from an MCP client. Download comes first.

1. **Skeleton and download:** minimal config, `check_setup` (slskd only), `request_release` with an `mbid` → MusicBrainz lookup → Soulseek search → rank → Candidate shortlist → `choose` → batch queued into Staging → `check_downloads` reports progress. No tagging.
2. **Tag and file:** embedded beets, default Layout, a placeholder genre, filing report.
3. **Free-text requests:** `artist` / `release` / `track` / `query`, the Release group choice, single Tracks.
4. **Genres:** mapping, source chain, genre choice, thin-genre Flag.
5. **Flags and Unavailables:** `list_pending`, `manage_pending`.
6. **Failures and stalls:** retry, fallback, stalled, `manage_download`.
7. **Duplicates:** OpenSubsonic index, its health-check probes.
8. **Discogs** and `elsewhere_url`.
9. **`preview_layout`.**
10. **Hot reload** and polish.
11. **`slskd-mcp setup`** and client registration.
12. **README** and the "Adopting an existing library" guide.

Slices 3–9 depend only on 1 and 2 (and 5 where they save Flags or Unavailables), so they can run in parallel. The release workflow depends on nothing and can be built at any point; the first tag waits for the end-to-end smoke test.
