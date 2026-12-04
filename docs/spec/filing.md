# Tagging and filing

From [Tagging and filing engine: beets vs. direct API vs. Picard](https://github.com/xandreiAThome/slskd-mcp/issues/4), [Implementation language and tagging engine](https://github.com/xandreiAThome/slskd-mcp/issues/6) ([ADR 0001](../adr/0001-python-with-embedded-beets.md)), [Library layout template](https://github.com/xandreiAThome/slskd-mcp/issues/10) and [MCP tool surface](https://github.com/xandreiAThome/slskd-mcp/issues/12).

## Embedded beets

- beets is embedded through a small `ImportSession` subclass, not the `beet` CLI, so outcomes (weak-match skip, duplicate) come back structured.
- Pinned to one minor version (`beets==2.14.*`). **Every beets import lives in the `filing` module.** A beets upgrade is a deliberate, tested change.
- **Private instance:** slskd-mcp generates its own beets config into the data folder on every config load. It never reads or changes a beets setup the user already has.
- **Ephemeral database:** each tagging run uses a fresh temporary beets SQLite DB on the MCP host rather than a persistent `beets.db` (see [ADR 0004](../adr/0004-tag-into-ready-folder.md)). Nothing goes stale when the user moves or deletes Releases from the Ready folder.
- **Release metadata:** beets' `musicbrainz` plugin is not loaded. Release-group browsing stays lean (`inc=artist-credits labels media recordings release-groups genres`). Right before beets tags a Release, slskd-mcp runs one rich `lookup_release(mbid)` through its own MusicBrainz client (`inc=artist-credits recordings media release-groups genres labels isrcs artist-rels recording-level-rels work-rels work-level-rels`), falling back to the stored `Download.release` if MusicBrainz cannot be reached. All MusicBrainz traffic still shares one 1 req/s queue ([ADR 0003](../adr/0003-release-metadata-from-our-own-musicbrainz-client.md)). Every MusicBrainz field that beets and `mediafile` natively support is mapped. Field names are beets':
  - **Release:** `album`, `mb_albumid`, `mb_releasegroupid`, `albumdisambig`, `releasegroupdisambig`, `asin`; album artist as credited (`albumartist`, `albumartists`), its MBIDs (`mb_albumartistid`, `mb_albumartistids`) and sort names (`albumartist_sort`, `albumartists_sort`); `year`/`month`/`day` and `original_year`/`month`/`day`; `country`, `disctotal`; `label` (the first label listed, with MusicBrainz's `[no label]` left out), `catalognum` (first catalogue number), and `catalognums` (all catalogue numbers); `albumtype` (the Release group's primary type, lowercase) and `albumtypes` (primary then secondary types); `albumstatus` (lowercase, such as `official`), `media` (the medium format, or `Media` when the media differ or one is unknown), `barcode`, `script`, `language` and `languages`; `comp` for Various Artists.
  - **Track:** `title`, `mb_trackid` (the recording), `mb_releasetrackid` (the Release track ID), `disc`, `disctitle`, `track`, `tracktotal`, `track_alt`, `media`, `isrc`, `work`, `mb_workid`, `work_disambig`, `arrangers`, `composers`, `composer_sort`, `lyricists`, `remixers`; the Track's own artist credit (`artist`, `artists`, `mb_artistid`, `mb_artistids`, `artist_sort`, `artists_sort`), which names featured artists. A Track without its own credit takes the Release's.
  - Plus `genre`, from us (step 2 below). A field MusicBrainz leaves empty is not written. Custom `mutagen` credits outside `mediafile` (`producer`, `engineer`, `mixer`, `writer`, `performer:*`) are not written.
  - `artist` and `albumartist` carry the name as credited ("Kanye West"), while the sort names are the artist's own ("Ye"). beets' own plugin differs: it writes the artist's canonical name in `artist` and the credited name in `artist_credit`.
  - **Matching ignores the edition fields:** the generated config sets beets' `match.distance_weights` for `label`, `catalognum` and `media` to 0. The import is pinned to the Release by MBID, so a rip tagged from another edition (another label, catalogue number or media) is not held as a weak match for it.

### Generated config

- `library`: ephemeral temporary DB per run; `directory`: `paths.ready` (default `<slskd_downloads>/ready`).
- Import: **copy**, quiet, `quiet_fallback: skip`, **flat** (the whole staging subfolder, subfolders included, is one import, so a Release is tagged or held as a whole). `flat` is forced after the passthrough. Staging keeps every file until the whole Release is in the Ready folder.
- `paths`: fixed Release folder shape (`$albumartist - $album%if{$original_year, ($original_year)}/$disc_prefix$track $title`). `per_disc_numbering` on.
- Plugins: `fetchart` (Cover Art Archive first) and `embedart` on. **All genre plugins off** (`lastgenre`, MusicBrainz `genres`).
- beets' default `replace` rules on; Unicode kept (no asciify) unless overridden through `[beets]`.
- Then the `[beets]` passthrough, minus the denylist ([`config.md`](config.md)).

## Filing a succeeded Download

1. **Adopt embedded edition (when unpinned):** when the Download (or retried `weak-match` / `filing-failed` Flag) was not explicitly pinned to a Release by `mbid`, read `mb_albumid` from every audio file in the staged folder via `mediafile`. If every audio file agrees on the exact same non-empty `mb_albumid` and it differs from the pre-chosen Release's MBID, look it up through our MusicBrainz client (`lookup_release`).
   - If MusicBrainz is temporarily unreachable (`ServiceUnavailable`), treat the attempt as transient `filing_failed` rather than falling back to the pre-chosen Release and falsely tripping `weak-match`.
   - If the MBID is unknown (`None` / 400 / 404), keep the pre-chosen Release.
   - Adopt the looked-up Release when it belongs to the same Release group (`release_group_id` matches), has status `Official` (case-insensitive), and—for a single-Track Download—contains the wanted Track (`recording_id` first, then case-insensitive title). Otherwise keep the pre-chosen Release.
2. Re-run the duplicate check ([`duplicates.md`](duplicates.md)) against the Release being filed (the adopted Release when adopted), unless the Download allows a duplicate. A same-Release hit, from the OpenSubsonic server or from beets' own duplicate detection (keyed on `mb_albumid`), ends the Download as `duplicate`, held in Staging.
3. Import the staging subfolder pinned to the Release (`search_id = <MBID>`), with `genre` set to all decided specific genres (multi-valued) from the Download record (kept unchanged on edition adoption, since the Release group is unchanged).
   - **A single Track** is imported as a beets singleton pinned to its Track, carrying the Release's fields too, so it lands in the Release's folder under the same shape. Anything below a strong match is held as a weak match, like a Release.
   - **`.lrc` lyrics sidecars** in the same staging folder as an imported audio file (matching its stem or `<filename>.lrc`) are copied beside the filed audio file with the same stem (`.lrc`) and follow the same no-overwrite collision rules (not included in the audio `paths` list).
   - Genres are decided before download ([`genres.md`](genres.md)). A missing-release override download has no Release to decide them by, so its genre is decided when its Flag is retried and the Release resolves, as at resolve time. A thin genre raises the thin-genre Flag then.
4. **Weak or partial match:** anything below beets' strong recommendation (missing Tracks, or audio files matching no Track, anywhere in the staging subfolder, cap it at medium); beets skips it; the files stay in Staging and a blocking `weak-match` Flag is raised with the staged folder as subject (against the adopted Release if one was adopted, with no fallback to retry the pre-chosen Release).
5. **Failure:** any error during the import (a copy, a tag write, beets.db) undoes it, including a tag write that beets itself only logs: the files copied so far, any copied `.lrc` sidecars, a half-written one and the cover art this import wrote are removed from the Library (never art that was there before), emptied folders are pruned, and the Release's rows leave beets.db. Staging is untouched, so a partial Release is never filed. The Download is reported `filing_failed` and filed again on the next check. If the undo itself can't remove something, the report lists it, and the Download is not tried again: the user removes the leftovers and re-requests.
   - **Capped at 3 in a row** ([#41](https://github.com/xandreiAThome/slskd-mcp/issues/41)). The Download record counts its failed filings (`filing_attempts`). The third failure in a row ends the automatic retries: the Download record is deleted, the files stay in Staging, and a blocking `filing-failed` Flag is raised with the staged folder as subject, the reason, the Release (and Track), and the genres. The Download is reported `flagged` (`filing-failed`) once. A success needs no reset: the Download is no longer followed. A failure that left files in the Library is not counted; it stops at once, as above.
   - **A new Flag kind, not `weak-match`.** The two hold a staged folder and retry it the same way, but they need different things from the user: a weak match needs the right Release (an `mbid`), a filing failure needs the cause fixed (a writable Library, free space). Its own kind keeps the reason and hint right, and lets `list_pending` and `manage_pending` select filing failures alone.
   - **Retry** (`manage_pending` `retry`, only on request): re-import the staged folder now, as a fresh attempt; the three automatic ones don't count against it. Filed, the Flag clears like any blocking Flag. Failing again, it stays `flagged` with the new reason and the Flag's own `attempts` counts the retry; nothing is retried automatically after it. An `mbid` pins it to another Release, as for `weak-match` (skipping embedded-MBID adoption; unpinned retries of `weak-match` and `filing-failed` Flags from unpinned requests still run embedded-MBID adoption).
6. **Filed:** the files beets imported and their matching `.lrc` sidecars are deleted from Staging, and emptied staging folders too. Other files beets didn't import (`.cue`, `.log`, scans, unmatched `.lrc`) stay. This is best effort: the Release is filed either way, and is not filed again. The report lists the new paths (and reports the adopted Release in `release` when adopted), plus notes:
   - `edition-adopted`: the staged files' embedded `mb_albumid` pointed to another official Release in the same Release group, so it was filed under that edition instead of the pre-chosen one;
   - `quality-mismatch`: the real bit depth read from the files falls in a tier the user rejected (a note, not a Flag);
   - `path-collision`: an existing file sat at the target path; beets' unique suffix applied, and both paths are listed. This covers the cover art too: art already in the Release's folder under the art name (`cover`, or `art_filename`) with any image extension is kept and reported; the new art gets the suffix when the extension matches (`cover.1.jpg`), and sits beside it otherwise (`cover.png` and `cover.jpg`);
   - `staging-leftover`: imported files that could not be deleted from Staging (e.g. slskd owns it), listed for the user to remove.
7. Clear blocking Flags for this Release, delete the Download record, and attach the Library path(s) to any thin-genre Flag.

**Filing never overwrites or changes an existing file in the Library.**

## Ready folder naming

All Releases and single Tracks land in the **Ready folder** (`paths.ready`, default `<slskd_downloads>/ready`) with one consistent shape:

```
$albumartist - $album%if{$original_year, ($original_year)}/$disc_prefix$track $title
```

Example: `Radiohead - OK Computer (1997)/01 Airbag.flac` (and `1-01` / `2-01` for multi-disc Releases).

- The artist is the **album artist as credited**, not the sort name ("The Beatles").
- The year is the **Release group's original year**, dropped cleanly when unknown (`OK Computer/`, never `()` or `0000`).
- Single Tracks use the same Release-folder shape (`Daft Punk - Discovery (2001)/11 Veridis Quo.flac`).
- Moving Releases from the Ready folder into the Library is the user's responsibility ([ADR 0004](../adr/0004-tag-into-ready-folder.md)).
