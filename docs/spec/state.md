# State: Flags, Unavailables and Download records

From [Saving and retrying Flags and Unavailables](https://github.com/xandreiAThome/slskd-mcp/issues/11), with [Waiting for downloads to finish within a conversation](https://github.com/xandreiAThome/slskd-mcp/issues/8) and [Handling failed and stalled Downloads](https://github.com/xandreiAThome/slskd-mcp/issues/14).

## Storage

- One SQLite file, `state.db`, in the data folder. Never in Staging or the Ready folder.
- SQLAlchemy 2.0 typed models; Alembic migrations applied automatically at server start.
- **Backup before migrating:** when a migration is pending, `state.db` is first copied to `state.db.bak-<old revision>`. Only the latest backup is kept.
- **Newer than this build:** if `state.db` is at an Alembic revision this build doesn't know (a downgrade), the server refuses to start with "state.db was written by a newer slskd-mcp (revision X); upgrade, or restore a backup". `check_setup` reports the same as a `fail`. See [`releases.md`](releases.md).
- Staging paths are stored **relative to the Staging root**, so a changed mount or path doesn't break records.
- **No history:** a cleared or dismissed entry is deleted.

## Tables

| Table | Holds |
|---|---|
| Download | One per Download: see [`downloads.md`](downloads.md). Also the Release's excluded uploaders and attempt count while failures are being handled, how many times in a row filing it has failed, whether its edition was explicitly pinned by MBID, and whether `auto_download` was enabled |
| Flag | One per (subject, kind) |
| Unavailable | One per (Release ID, Track or none) |
| Genre override | One per Release group |

## Flags

Each kind is fixed as blocking or advisory.

| Kind | Type | Subject | Raised when |
|---|---|---|---|
| `missing-release` | blocking | the request (or the staged folder after an override download) | The Release isn't in MusicBrainz |
| `weak-match` | blocking | the staged folder | beets skipped the import as a weak or partial match |
| `filing-failed` | blocking | the staged folder | Filing failed 3 times in a row ([`filing.md`](filing.md)) |
| `thin-genre` | advisory | the Release group | Queued with a thin genre; gains the Ready folder path(s) once tagged |

- Raising the same (subject, kind) again updates the existing record. A Release can carry several Flags.
- `missing-release` keeps the original request (artist, title, single Track or not) so a retry can re-resolve it, plus the Discogs link or `elsewhere_url`. Only the Discogs ID and URL are stored.
- `weak-match` and `filing-failed` record whether the edition was explicitly pinned by MBID (`pinned_edition`), so an unpinned `retry` knows whether embedded-MBID adoption applies.
- A Flag that holds a Download's staged folder (`weak-match`, `filing-failed`, a staged `missing-release` override) copies the Download's `allow_duplicate`, so its retry files the Release even when it is already in the Library or the Ready folder.
- Two editions of one Release group share one `thin-genre` Flag: its subject is the Release group MBID.

## Unavailables

Records: MusicBrainz Release and Release group IDs; whole Release or single Track (plus recording ID); the Top-level genre decided at resolve time; the best near-miss; the Discogs link if any; `first_seen`, `last_tried`, `attempts`.

## Retry

Only when the user asks (`manage_pending` `retry`); never automatic. Targets one entry, a kind, or everything, optionally filtered by `last_tried_before`.

- **Unavailable:** search and rank again through the normal Candidate choice or `auto_download`. Unavailables retried together share one combined table, and the saved genre is reused.
- **`missing-release`:** re-resolve in MusicBrainz, optionally with an MBID the user pastes in. If there's a staged folder it's imported; otherwise the normal request flow follows.
- **`weak-match`:** re-import the staged folder, optionally pinned to a user-given MBID.
- **`filing-failed`:** re-import the staged folder, once, as a fresh attempt.
- A re-import files by the same rules as a Download's filing: the duplicate check (Library and Ready), embedded-MBID adoption, the Release-group fallback, and fresh genres ([`filing.md`](filing.md)). A Release that is already filed keeps the Flag, with the new reason.
- **`thin-genre`:** fetch the votes again. If no longer thin, the Flag clears; if the files are still in the Ready folder, only the `genre` tag is rewritten in place (the Library is never touched). A Download of the Release group not yet tagged uses the new genres.

## Clearing

Automatic on success:

- An Unavailable clears when a Download for it is **queued**: a Download of any edition in the same Release group (the same Track, for a single Track) clears it, since ranking may switch editions anyway.
- A blocking Flag clears when its Release is **filed**: the Flag on the staged folder that was filed, and any Flag on that Release that holds no staged folder. A Flag on another staged copy of the same Release stays, since its files are still in Staging.
- A `thin-genre` Flag clears when it is no longer thin.

**Dismiss** removes any entry. Dismissing a blocking Flag leaves the staged files unless `delete_files` is passed.

## Thin-genre override

The user can accept a Release group's current genres as enough. This saves an override on the Release group; no thin-genre Flag is raised again for its Releases or Tracks, and any existing one is cleared. It changes no tags or folders, and it can be listed (`genre-override` kind) and removed.

## Counts line

Every tool response ends with "N Flags, M Unavailables waiting" when either count isn't zero.
