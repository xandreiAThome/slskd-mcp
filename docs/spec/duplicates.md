# Duplicates and the Library index

From [Detecting duplicates in the Library and staging](https://github.com/xandreiAThome/slskd-mcp/issues/15) ([ADR 0002](../adr/0002-opensubsonic-server-as-library-index.md)), [OpenSubsonic support and MusicBrainz IDs across music servers](https://github.com/xandreiAThome/slskd-mcp/issues/16) and [MCP tool surface](https://github.com/xandreiAThome/slskd-mcp/issues/12).

## The Library index

- **An OpenSubsonic server is required** (`[opensubsonic]`) and is the Library index. slskd-mcp keeps no index of the Library: no beets-DB adoption, no scan, no `startScan`.
- **Staging, Ready folder and Downloads** are checked against slskd-mcp's own Download records and Flags in `state.db` plus Releases currently sitting in the Ready folder. These also cover the lag before the OpenSubsonic server indexes something the user moved into the Library.
- Facts relied on: `AlbumID3.musicBrainzId` is the Release ID; `Child.musicBrainzId` is the **recording** ID on every researched server. There is no Release group ID field.
- **`path` is never relied on.** A duplicate is identified by artist, album, edition and the server's album ID, with `path` only when the server returns one.

## Capability probe

At startup and in `check_setup`:

1. Sample ~50 albums and see whether `musicBrainzId` comes back.
2. If IDs exist, run `search3` with one of them to see which ID lookups work.

| Result | Mode |
|---|---|
| IDs come back, `search3` matches IDs | **Fast path:** query the IDs directly |
| IDs come back, no ID lookup | **Portable path:** text search, then compare IDs |
| No IDs on any sampled album | **Name-only:** text search; Library hits are `possible`. `check_setup` warns, it doesn't fail |

Don't trust the `openSubsonic` flag or the server version for this; only the probe.

## The check

Inputs: the resolved Release, every Release ID in its Release group (already fetched for ranking), and for a single Track its recording ID. A Release requested by `mbid` has no Release group browse, so only the Release itself is known: its other editions are not looked for.

- **Fast path:** `search3` with the Release ID, then the other Release IDs (and the recording ID for a Track, when the probe found recording IDs searchable; otherwise the Track's title, as on the portable path).
- **Portable path:** `search3` on the album (or track) title, then compare returned `musicBrainzId` values against those IDs.
- **Name-only:** the portable path's text search; nothing carries an ID, so every hit is compared by name.
- A `possible` hit is one whose album (or song) has no MusicBrainz ID and whose title and artist equal the request's, ignoring case, accents and punctuation. The fast path asks only by ID, so it finds none.
- Each Library album is reported once, as its strongest kind: a Track on the Release itself is `same-release`, not `track-elsewhere`.
- `downloading` and `held` cover the whole Release group. A single-Track Download (or Flag) is a Duplicate only of a request for the whole Release or for that same Track. A missing-release override download, and a missing-release Flag with no Release, aren't matched.
- An unreachable server ends the item with an `error` (service `opensubsonic`), like any service failure.

Kinds, strongest first:

| Kind | Meaning | Effect |
|---|---|---|
| `same-release` | The Release is in the Library | **Stops** the item (`duplicate_stopped`) unless `allow_duplicate: true`, which skips the check altogether |
| `other-edition` | Another Release of the same Release group | Duplicate choice |
| `track-elsewhere` | Single-Track request whose recording is on a Release in the Library | Duplicate choice |
| `possible` | A text match whose album has no MusicBrainz ID | Duplicate choice |
| `downloading` | An active Download (incl. settled, not yet filed) for the same Release or Release group | Duplicate choice |
| `held` | Held in Staging with a blocking Flag (reported with the Flag kind) | Duplicate choice; a same-Release `held` match tells the model to resolve the Flag instead |

## When it runs

1. **After MusicBrainz resolves, before the Soulseek search:** the main check, once the genre is decided (also when an Unavailable is retried). The duplicate choice has one choice, `download_anyway`, which goes on to the Soulseek search; not choosing leaves the item. A fallback after a failed Download is not checked again.
2. **Before moving to the Ready folder:** a repeat of the OpenSubsonic check (the Release itself only: `same-release`) plus a Ready-folder check. A `same-release` hit holds the files in Staging and ends the Download in the **`duplicate`** state, which is neither a Flag nor an Unavailable. The Download record keeps the existing copies, so `check_downloads` reports the same copy every time, after a restart too, without checking again. The user picks, with `manage_download`:
   - `discard`: delete the staging folder and the record;
   - `file_anyway`: tag and move into the Ready folder with `allow_duplicate`. It returns the Download as `check_downloads` would report it.

   A `duplicate` Download is never moved or deleted without the user's say-so (`cancel` deletes it too, being explicit). It can't be switched. A Download requested with `allow_duplicate` skips the repeat check. If the OpenSubsonic server can't be reached at tagging time, it counts as failed (`filing_failed`).
3. **Retrying a staged Flag** (`weak-match`, `filing-failed`, a staged `missing-release`): the same repeat check as a Download's, against the Library index and the Ready folder, unless the Flag carries `allow_duplicate` from its Download. A `same-release` hit keeps the Flag standing, with the existing copy in its reason; the user dismisses it or retries it pinned to another Release.

## Folder rule

`paths.ready` and the Staging folder (`slskd_downloads/staging_subdir`) must not overlap ([`config.md`](config.md)), and neither should be inside the OpenSubsonic server's music folder.
