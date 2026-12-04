# Genres

From [Fitting genres to the library and the thin-genre rule](https://github.com/xandreiAThome/slskd-mcp/issues/9), narrowed by [ADR 0004](../adr/0004-tag-into-ready-folder.md). Builds on [MusicBrainz API: resolving releases, genres, and rate limits](https://github.com/xandreiAThome/slskd-mcp/issues/3).

All genre logic lives in slskd-mcp; beets' genre plugins are off. Top-level genre folders (`[genres]`, `learned-genres.toml`, and genre-choice prompts) were dropped in ADR 0004; slskd-mcp writes only the specific `genre` tag and raises the advisory `thin-genre` Flag.

## Sources, in order

1. MusicBrainz Release group and Release genres (every genre with at least 1 positive vote).
2. Discogs genres and styles, only when a token is set.
3. MusicBrainz artist genres. These fill in the tag or Flag suggestions only. They never prevent a thin-genre Flag.
4. The model suggestion.

MusicBrainz genre lists are not sorted by count. Sort them from highest votes to lowest.

## Tag

- The `genre` tag holds every genre with at least 1 positive vote from the winning source, sorted from highest votes to lowest, as multiple values. MusicBrainz genre names stay lowercase as returned.
- Whenever MusicBrainz has at least 1 voted genre on the Release or Release group, write those MusicBrainz genres to the `genre` tag. Fall back to Discogs, then Artist genres, then the model suggestion for the `genre` tag only when MusicBrainz has 0 voted genres.
- Decided at resolve time, before downloading, and saved on the Download record.

## Thin-genre Flag

- Raised when MusicBrainz has `musicbrainz.thin_genre_max` (default `1`) or fewer distinct voted genres (count at least 1) across the Release group and Release. Zero or 1 distinct voted genres is thin by default; 2 or more clears it.
- Computed from MusicBrainz only, and raised even when MusicBrainz had 1 voted genre or another source filled the gap.
- Advisory, with the Release group as subject ([`state.md`](state.md)). Saved when the Download is queued, and shown right away in the Candidate choice and the completion report.
- Carries the voting link `https://musicbrainz.org/release-group/<mbid>/tags` and the suggested genres to vote for, taken from the fallback chain (Discogs, then Artist genres, then the model suggestion) even when 1 MusicBrainz genre was written to the `genre` tag.
- On `manage_pending` `retry`: if MusicBrainz now has more than `musicbrainz.thin_genre_max` distinct voted genres, retag the files in place with all voted MusicBrainz genres only if they are still in the Ready folder. Otherwise report the updated genres and clear the Flag without touching the Library.
- Not raised for a Release group with a thin-genre override.
