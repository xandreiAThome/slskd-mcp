# Duplicates and the Library index

From [Detecting duplicates in the Library and staging](https://github.com/xandreiAThome/slskd-mcp/issues/15) ([ADR 0002](../adr/0002-opensubsonic-server-as-library-index.md)), [OpenSubsonic support and MusicBrainz IDs across music servers](https://github.com/xandreiAThome/slskd-mcp/issues/16) and [MCP tool surface](https://github.com/xandreiAThome/slskd-mcp/issues/12).

## The Library index

- **An OpenSubsonic server is required** (`[opensubsonic]`) and is the Library index. slskd-mcp keeps no index of the Library: no beets-DB adoption, no scan, no `startScan`.
- **Staging and Downloads** are checked against slskd-mcp's own Download records and Flags in `state.db`. These also cover the lag before the server indexes something just filed.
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

Inputs: the resolved Release, every Release ID in its Release group (already fetched for ranking), and for a single Track its recording ID.

- **Fast path:** `search3` with the Release ID, then the other Release IDs (and the recording ID for a Track).
- **Portable path:** `search3` on the album (or track) title, then compare returned `musicBrainzId` values against those IDs.

Kinds, strongest first:

| Kind | Meaning | Effect |
|---|---|---|
| `same-release` | The Release is in the Library | **Stops** the item (`duplicate_stopped`) unless `allow_duplicate: true` |
| `other-edition` | Another Release of the same Release group | Duplicate choice |
| `track-elsewhere` | Single-Track request whose recording is on a Release in the Library | Duplicate choice |
| `possible` | A text match whose album has no MusicBrainz ID | Duplicate choice |
| `downloading` | An active Download (incl. settled, not yet filed) for the same Release or Release group | Duplicate choice |
| `held` | Held in Staging with a blocking Flag (reported with the Flag kind) | Duplicate choice; a same-Release `held` match tells the model to resolve the Flag instead |

## When it runs

1. **After MusicBrainz resolves, before the Soulseek search:** the main check.
2. **At filing:** beets' duplicate detection (keyed on the Release ID) plus a repeat of the OpenSubsonic check. A `same-release` hit holds the files in Staging and ends the Download in the **`duplicate`** state, which is neither a Flag nor an Unavailable. `check_downloads` reports the existing copy. The user picks:
   - `discard`: delete the staging folder;
   - `file_anyway`: file with `allow_duplicate`; `%aunique{}` keeps the copies apart.

   A `duplicate` Download is never filed or deleted without the user's say-so.

## Folder rule

`paths.library` and `paths.slskd_downloads` must not overlap ([`config.md`](config.md)), so Staging is never indexed by the music server.
