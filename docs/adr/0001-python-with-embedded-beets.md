# Python, with beets embedded as a private tagging engine

slskd-mcp is written in Python so it can embed beets, which does the matching, tag writing, cover art and filename normalization into the Ready folder (see [ADR 0004](0004-tag-into-ready-folder.md); auto-filing into the Library was dropped before `0.1.0`). Building those parts by hand is the largest and riskiest work in the project. We embed beets through an `ImportSession` subclass instead of running the `beet` CLI, so outcomes such as "weak match, skipped" come back as structured results that become Flags. This means relying on beets internals that aren't a public API, so beets is pinned to one minor version and every beets call stays in one module. Decided in [Implementation language and tagging engine](https://github.com/xandreiAThome/slskd-mcp/issues/6).

## Considered Options

- **TypeScript, with direct tagging on node-taglib-sharp:** no second database and full control. But we would have to build file-to-track matching, tag mapping for each format, path templating and sanitisation, art handling and a duplicate index ourselves.
- **Python, with direct tagging on mutagen/mediafile:** this keeps most of that build cost and gains little over beets.
- **Picard:** GUI only, with no headless mode and no structured results.
- **The `beet import -q` CLI as a subprocess:** a stable surface, but results would have to be scraped from a log.

## Consequences

- **Private beets instance:** slskd-mcp owns its own instance and generates its config from ours. It never uses or changes a beets setup the user already has.
- **Ephemeral database:** each tagging run uses a fresh temporary beets SQLite DB on the MCP host rather than a persistent `beets.db`, so nothing goes stale when the user moves or deletes Releases from the Ready folder. Duplicate checks live in the OpenSubsonic server ([ADR 0002](0002-opensubsonic-server-as-library-index.md)), `state.db`, and the Ready folder.
- **Genre plugins off:** all beets genre plugins (`lastgenre`, MusicBrainz `genres`) stay off. beets drops MusicBrainz genre vote counts, and the thin-genre Flag needs them. Our server chooses the genre and passes it in with `--set genre=…`.
- **Upgrading beets:** a beets upgrade is a deliberate change that has to be tested, not a dependency bump.
