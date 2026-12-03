# Tag into a Ready folder; the user owns moving into the Library

slskd-mcp finds, downloads, tags (with MusicBrainz metadata and cover art), and normalizes filenames for Releases into a **Ready folder** (`paths.ready`, defaulting to `<slskd_downloads>/ready`). Moving tagged Releases from the Ready folder into the **Library** is the user's responsibility, and slskd-mcp never writes to the Library.

## Considered Options

- **Auto-filing into a configured Library Layout (`paths.library`, Layout presets, `[layout_custom]`, `preview_layout`, Top-level genres, and an "Adopting an existing library" guide):** we built this first and dropped it before `0.1.0`. Real personal Libraries have bespoke hierarchies (for example, regional trees such as `OPM/<Genre>/...` alongside standard genre trees) that fixed presets cannot express cleanly; writing directly to the Library raises the stakes of any mistake against existing music and Navidrome user stats; and maintaining a persistent `beets.db` goes stale as soon as the user moves or deletes Releases by hand.
- **Tags-only in place in the Staging folder:** avoids a second folder, but leaves finished, verified Releases mixed with in-progress downloads and `weak-match` holds, and leaves messy Soulseek filenames for the user to rename by hand.

## Consequences

- **Removed from v1:** `paths.library`, `layout`, `[layout_custom]`, `preview_layout` (7 MCP tools instead of 8), Top-level genres (`[genres]`, `learned-genres.toml`, genre-choice prompts), persistent `beets.db` (and its `beets.version` / backup handling), and the "Adopting an existing library" guide.
- **Added:** optional `paths.ready` (default `<slskd_downloads>/ready`, a non-overlapping sibling of Staging) with one consistent Release folder shape (`Artist - Album (Year)/01 Title.ext`, `1-01` for multi-disc) for both full Releases and single Tracks.
- **Stateless beets:** embedded beets runs with a fresh ephemeral DB per tagging run; duplicate detection uses the OpenSubsonic server (read-only Library index, [ADR 0002](0002-opensubsonic-server-as-library-index.md)), `state.db`, and the Ready folder.
- **`thin-genre` Flags:** remain advisory MusicBrainz-curation reminders; retrying one retags in place only if the Release is still in the Ready folder, and otherwise reports the updated genres and clears the Flag without touching the Library.
