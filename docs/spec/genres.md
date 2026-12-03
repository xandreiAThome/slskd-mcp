# Genres

From [Fitting genres to the library and the thin-genre rule](https://github.com/xandreiAThome/slskd-mcp/issues/9), narrowed by [ADR 0004](../adr/0004-tag-into-ready-folder.md). Builds on [MusicBrainz API: resolving releases, genres, and rate limits](https://github.com/xandreiAThome/slskd-mcp/issues/3).

All genre logic lives in slskd-mcp; beets' genre plugins are off. Top-level genre folders (`[genres]`, `learned-genres.toml`, and genre-choice prompts) were dropped in ADR 0004; slskd-mcp writes only the specific `genre` tag and raises the advisory `thin-genre` Flag.

## Sources, in order

1. MusicBrainz **Release group + Release** genres, unless thin.
2. **Discogs** genres and styles, only when a token is set.
3. MusicBrainz **artist** genres. These fill in the tag only; they never prevent a thin-genre Flag.
4. The **model's suggestion**.

MusicBrainz genre lists aren't sorted by count; sort them ourselves.

## Tag

- The `genre` tag holds the **top 3 specific genres** by votes from the winning source, as multiple values.
- Decided at resolve time, **before downloading**, and saved on the Download record.

## Thin-genre Flag

- Raised when no Release group or Release genre has at least `musicbrainz.thin_genre_votes` votes (default **2**). No genres at all is thin.
- Computed from **MusicBrainz only**, and raised even when another source filled the gap.
- **Advisory**, with the Release group as subject ([`state.md`](state.md)). Saved when the Download is queued, and shown right away in the Candidate choice and the completion report.
- Carries the voting link `https://musicbrainz.org/release-group/<mbid>/tags` and the **suggested genres to vote for**, taken from whichever source filled the gap.
- On `manage_pending` `retry`: if MusicBrainz now has enough votes, retag the files in place **only if they are still in the Ready folder**; otherwise report the updated genres and clear the Flag without touching the Library.
- Not raised for a Release group with a thin-genre override.
