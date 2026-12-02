# Genres

From [Fitting genres to the library and the thin-genre rule](https://github.com/xandreiAThome/slskd-mcp/issues/9), amended by [Config shape and loading](https://github.com/xandreiAThome/slskd-mcp/issues/13). Builds on [MusicBrainz API: resolving releases, genres, and rate limits](https://github.com/xandreiAThome/slskd-mcp/issues/3).

All genre logic lives in slskd-mcp; beets' genre plugins are off.

## Mapping

- `[genres]` in config lists the **Top-level genres**, each with the MusicBrainz genres that belong under it. A default table ships with the tool; a `[genres]` section replaces it entirely.
- **Learned mappings:** when the user confirms a fit for a specific genre the table didn't cover (e.g. `hyperpop → Electronic`), it is saved in a learned-mappings file in the data folder (via `choose(…, remember: true)`). Config entries take precedence over learned ones. The config file is never written for this.
- **Format version:** the learned-mappings file has a top-level `version = 1`; a missing `version` is read as 1. A `version` newer than the build knows is an error reported by `check_setup`, learned mappings are not used, and the file is never overwritten. See [`releases.md`](releases.md).
- Matching is by normalised name: lowercase, hyphens and spaces treated the same.

## Sources, in order

1. MusicBrainz **Release group + Release** genres, unless thin.
2. **Discogs** genres and styles, only when a token is set.
3. MusicBrainz **artist** genres. These fill in the folder and tag only; they never prevent a thin-genre Flag.
4. The **model's suggestion**, for both the Top-level genre and the specific genres.

MusicBrainz genre lists aren't sorted by count; sort them ourselves.

## Choosing the Top-level genre

- Map each specific genre through the table and sum votes per Top-level genre; the highest total wins.
- The fit is **unclear** when nothing maps or two Top-level genres tie. The flow returns a genre choice with the candidate Top-level genres and the specific genres, and the model suggests one in chat.
- Decided at resolve time, **before downloading**. It is shown in the Candidate choice and saved on the Download record; filing uses the saved value, possibly in a later conversation.
- With `auto_download`, an unclear fit takes the model's suggestion without asking, and the summary says so.

## Tag vs. folder

- The folder level (in genre Layouts) is the Top-level genre.
- The `genre` tag holds the **top 3 specific genres** by votes from the winning source, as multiple values.

## Thin-genre Flag

- Raised when no Release group or Release genre has at least `musicbrainz.thin_genre_votes` votes (default **2**). No genres at all is thin.
- Computed from **MusicBrainz only**, and raised even when another source filled the gap.
- **Advisory**, with the Release group as subject ([`state.md`](state.md)). Saved when the Download is queued, and shown right away in the Candidate choice and the filing report.
- Carries the voting link `https://musicbrainz.org/release-group/<mbid>/tags` and the **suggested genres to vote for**, taken from whichever source filled the gap.
- Not raised for a Release group with a thin-genre override.
