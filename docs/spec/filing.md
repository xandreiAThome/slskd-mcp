# Tagging and filing

From [Tagging and filing engine: beets vs. direct API vs. Picard](https://github.com/xandreiAThome/slskd-mcp/issues/4), [Implementation language and tagging engine](https://github.com/xandreiAThome/slskd-mcp/issues/6) ([ADR 0001](../adr/0001-python-with-embedded-beets.md)), [Library layout template](https://github.com/xandreiAThome/slskd-mcp/issues/10) and [MCP tool surface](https://github.com/xandreiAThome/slskd-mcp/issues/12).

## Embedded beets

- beets is embedded through a small `ImportSession` subclass, not the `beet` CLI, so outcomes (weak-match skip, duplicate) come back structured.
- Pinned to one minor version (`beets==2.14.*`). **Every beets import lives in the `filing` module.** A beets upgrade is a deliberate, tested change.
- **Private instance:** slskd-mcp generates its own beets config into the data folder on every config load. It never reads or changes a beets setup the user already has.
- `beets.db` lives in the data folder, never in the Library (SQLite over NFS/SMB is unreliable). It only knows Releases slskd-mcp filed, so it is not the duplicate index.
- **beets version marker:** a `beets.version` file next to `beets.db` records the beets version that last opened it. When the running beets version differs, `beets.db` is first copied to `beets.db.bak-<old version>` (beets migrates its own schema, which can't be undone), then the marker is updated. A `beets.db` with no marker counts as a version change, backed up to `beets.db.bak-unknown`. The new backup is written before older ones are deleted, and if the copy fails the marker is left as it was, so the next config load tries again. Only the latest backup is kept, and beets' own per-migration backups are off. A release that moves the beets pin says so under its Upgrade notes ([`releases.md`](releases.md)).
- **Release metadata:** beets' `musicbrainz` plugin is not loaded. The Download's Release, already looked up through slskd-mcp's MusicBrainz client, is handed to beets by an in-process metadata source, so all MusicBrainz traffic shares one 1 req/s queue ([ADR 0003](../adr/0003-release-metadata-from-our-own-musicbrainz-client.md)). Everything comes from the one Release lookup (`inc=artist-credits recordings media release-groups genres labels`), with no further MusicBrainz requests. Field names are beets':
  - **Release:** `album`, `mb_albumid`, `mb_releasegroupid`; album artist as credited (`albumartist`, `albumartists`), its MBIDs (`mb_albumartistid`, `mb_albumartistids`) and sort names (`albumartist_sort`, `albumartists_sort`); `year`/`month`/`day` and `original_year`/`month`/`day`; `country`, `disctotal`; `label` and `catalognum` (the first label and catalogue number listed, as beets' own MusicBrainz plugin; MusicBrainz's `[no label]` is left out); `albumtype` (the Release group's primary type, lowercase) and `albumtypes` (primary then secondary types); `albumstatus`, `media` (the medium format, or `Media` when the media differ or one is unknown), `barcode`, `script`, `language`; `comp` for Various Artists.
  - **Track:** `title`, `mb_trackid` (the recording), `disc`, `track`, `tracktotal`, `media`; the Track's own artist credit (`artist`, `artists`, `mb_artistid`, `mb_artistids`, `artist_sort`, `artists_sort`), which names featured artists. A Track without its own credit takes the Release's.
  - Plus `genre` and `top_genre`, from us (step 2 below). A field MusicBrainz leaves empty is not written.
  - `artist` and `albumartist` carry the name as credited ("Kanye West"), while the sort names are the artist's own ("Ye"). beets' own plugin differs: it writes the artist's canonical name in `artist` and the credited name in `artist_credit`.
  - **Matching ignores the edition fields:** the generated config sets beets' `match.distance_weights` for `label`, `catalognum` and `media` to 0. The import is pinned to the Release by MBID, so a rip tagged from another edition (another label, catalogue number or media) is not held as a weak match for it.

### Generated config

- `library`: `<data_dir>/beets.db`; `directory`: `paths.library`.
- Import: **copy**, quiet, `quiet_fallback: skip`, **flat** (the whole staging subfolder, subfolders included, is one import, so a Release is filed or held as a whole). `flat` is forced after the passthrough. Staging keeps every file until the whole Release is in the Library (see Filing a succeeded Download).
- `paths`: compiled from the Layout (below). `per_disc_numbering` on.
- Plugins: `fetchart` (Cover Art Archive first) and `embedart` on. **All genre plugins off** (`lastgenre`, MusicBrainz `genres`).
- beets' default `replace` rules on; Unicode kept (no asciify) unless overridden through `[beets]`.
- Then the `[beets]` passthrough, minus the denylist ([`config.md`](config.md)).

## Filing a succeeded Download

1. Re-run the duplicate check ([`duplicates.md`](duplicates.md)), unless the Download allows a duplicate. A same-Release hit, from the OpenSubsonic server or from beets' own duplicate detection (keyed on `mb_albumid`), ends the Download as `duplicate`, held in Staging.
2. Import the staging subfolder pinned to the Download's Release (`search_id = <MBID>`), with `genre` set to the top 3 specific genres (multi-valued) and `top_genre` set to the Top-level genre, both from the Download record.
   - **A single Track** is imported as a beets singleton pinned to its Track, carrying the Release's fields too, so it lands in the Release's folder under the same Layout. Anything below a strong match is held as a weak match, like a Release.
   - Both are decided before download ([`genres.md`](genres.md)). A missing-release override download has no Release to decide them by, so its genre is decided when its Flag is retried and the Release resolves, as at resolve time: an unclear fit asks with a genre choice before filing, or under `auto_download` takes the model's suggestion from the original request; a thin genre raises the thin-genre Flag then.
3. **Weak or partial match:** anything below beets' strong recommendation (missing Tracks, or audio files matching no Track, anywhere in the staging subfolder, cap it at medium); beets skips it; the files stay in Staging and a blocking `weak-match` Flag is raised with the staged folder as subject.
4. **Failure:** any error during the import (a copy, a tag write, beets.db) undoes it, including a tag write that beets itself only logs: the files copied so far, a half-written one and the cover art this import wrote are removed from the Library (never art that was there before), emptied folders are pruned, and the Release's rows leave beets.db. Staging is untouched, so a partial Release is never filed. The Download is reported `filing_failed` and filed again on the next check. If the undo itself can't remove something, the report lists it, and the Download is not tried again: the user removes the leftovers and re-requests.
   - **Capped at 3 in a row** ([#41](https://github.com/xandreiAThome/slskd-mcp/issues/41)). The Download record counts its failed filings (`filing_attempts`). The third failure in a row ends the automatic retries: the Download record is deleted, the files stay in Staging, and a blocking `filing-failed` Flag is raised with the staged folder as subject, the reason, the Release (and Track), and the genres. The Download is reported `flagged` (`filing-failed`) once. A success needs no reset: the Download is no longer followed. A failure that left files in the Library is not counted; it stops at once, as above.
   - **A new Flag kind, not `weak-match`.** The two hold a staged folder and retry it the same way, but they need different things from the user: a weak match needs the right Release (an `mbid`), a filing failure needs the cause fixed (a writable Library, free space). Its own kind keeps the reason and hint right, and lets `list_pending` and `manage_pending` select filing failures alone.
   - **Retry** (`manage_pending` `retry`, only on request): re-import the staged folder now, as a fresh attempt; the three automatic ones don't count against it. Filed, the Flag clears like any blocking Flag. Failing again, it stays `flagged` with the new reason and the Flag's own `attempts` counts the retry; nothing is retried automatically after it. An `mbid` pins it to another Release, as for `weak-match`.
5. **Filed:** the files beets imported are deleted from Staging, and the staging subfolder too once empty. Files beets didn't import (`.cue`, `.log`, scans) stay. This is best effort: the Release is filed either way, and is not filed again. The report lists the new paths, plus notes:
   - `quality-mismatch`: the real bit depth read from the files falls in a tier the user rejected (a note, not a Flag);
   - `path-collision`: an existing file sat at the target path; beets' unique suffix applied, and both paths are listed. This covers the cover art too: art already in the Release's folder under the art name (`cover`, or `art_filename`) with any image extension is kept and reported; the new art gets the suffix when the extension matches (`cover.1.jpg`), and sits beside it otherwise (`cover.png` and `cover.jpg`);
   - `staging-leftover`: imported files that could not be deleted from Staging (e.g. slskd owns it), listed for the user to remove.
6. Clear blocking Flags for this Release, delete the Download record, and attach the Library path(s) to any thin-genre Flag.

**Filing never overwrites or changes an existing file in the Library.**

## Layouts

`layout` names a preset; the user never writes template syntax.

| Preset | Example |
|---|---|
| `genre-artist-album-year` (**default**) | `Rock/Radiohead/OK Computer (1997)/01 Airbag.flac` |
| `genre-artist-album` | `Rock/Radiohead/OK Computer/01 Airbag.flac` |
| `artist-album-year` | `Radiohead/OK Computer (1997)/01 Airbag.flac` |
| `artist-album` | `Radiohead/OK Computer/01 Airbag.flac` |
| `custom` | Raw beets path format from `[layout_custom].format`; suggested only when no preset fits the existing Library |

Presets compile to beets path formats using fields registered in process: `$top_genre` (from the Download record) and a disc prefix.

Rules for every preset:

- The artist folder is the **album artist as credited**, not the sort name ("The Beatles").
- The year is the **Release group's original year**. When unknown it is **dropped cleanly** (`OK Computer/`, never `()` or `0000`).
- `%aunique{}` adds a disambiguator only when two editions of the same album are both in the Library.
- One folder per Release. Tracks are `01 Title.ext`; `1-01` / `2-01` only when the Release has more than one disc.
- No special cases: compilations land under `Various Artists`; singles and EPs are filed like albums.
- A Layout change applies only to Releases filed after it. Already-filed Releases are never moved.

## `preview_layout`

See [`tools.md`](tools.md). It renders each preset against a real or sample Release, suggests a preset from the existing Library's top folder levels (a third, the Release folders, for a genre-first Library), and exports the compiled beets `paths:` config for the README's "Adopting an existing library" guide.

## Adopting an existing library (README guide)

Re-laying out or retagging existing music is not a server tool. The README explains doing it once, outside the server, with the user's own beets and the exported `paths:` config:

- **Move only** (`-A`, `write: no`): the safe default. Back up Navidrome's DB first.
- **Autotag and move:** adds MusicBrainz IDs. Back up Navidrome's DB and the music, since tags are rewritten.

Written against Navidrome 0.65.0; see [`verify.md`](verify.md).
