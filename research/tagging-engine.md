# Research: tagging and filing engine (beets vs. direct API vs. Picard)

Ticket: #4. Map: #1. Researched 2026-12-01 against primary sources (official docs, source, live API). The final choice is made in the grilling ticket (#6). This note only gives evidence and a recommendation.

Terms follow `GLOSSARY.md`: **Release**, **Release group**, **Track**, **Staging folder**, **Library**, **Flag**, **Unavailable**.

## The question

What tags the files of a downloaded **Release** in the **Staging folder** and files them into the **Library**? It has to fit the constraints in the map:

- It runs only when the client calls it (no daemon).
- The Library is just paths on the MCP host.
- The layout is a user-configured template (default `genre/artist/release`).
- The genre comes from the most-voted MusicBrainz genre, fitted into a configured list. A thin genre raises a **Flag**.
- A Release that is missing from MusicBrainz stays in staging with a Flag.
- Duplicates are checked against the Library and staging.

One point simplifies the comparison: **we already know the Release MBID before downloading**, because the map resolves MusicBrainz first. So we never need a fuzzy "which release is this?" search. We need to match files to Tracks on a known Release.

---

## 1. beets

**Runtime:** Python `>=3.11.5,<3.16`, MIT. Current version is 2.14.1. Its dependencies include `mediafile`, `confuse` and `requests`. It no longer depends on `musicbrainzngs`. ([pyproject.toml](https://github.com/beetbox/beets/blob/master/pyproject.toml))

### Non-interactive import pinned to a known release

All of the following come from the [CLI reference, `import`](https://beets.readthedocs.io/en/stable/reference/cli.html):

- `-q`: autotags "without ever bothering to ask for user input". Where it would normally ask, it runs the `quiet_fallback` action instead. That action is `skip` by default; `asis` is the alternative ([config](https://beets.readthedocs.io/en/stable/reference/config.html)).
- `--search-id ID`: "restrict the search to that ID instead of searching for other candidates". This is exactly our case: pass the Release MBID we already resolved.
- `--set field=value`: assigns a field on import, and the value accepts template syntax. This lets the MCP server inject the **top-level genre it chose** (e.g. `--set genre=Electronic`) and have the path template use it.
- `-m` / `-C` / `-W`: move, don't copy, don't write tags. Config also has `copy`, `move`, `link`, `hardlink` and `reflink` ([config](https://beets.readthedocs.io/en/stable/reference/config.html)).
- `-l LOGPATH`: logs skips, as-is imports and duplicate skips. `--pretend` lists what would be imported without importing it.
- By default beets "will proceed without asking if it finds a very close metadata match". `-t` (timid) turns that off. The threshold is `match.strong_rec_thresh` (0.04). `match.max_rec` caps the recommendation at "medium" when tracks are missing or unmatched ([config](https://beets.readthedocs.io/en/stable/reference/config.html)).

Taken together: `beet import -q --search-id <MBID> --set genre=<G> <staging dir>` either files a strongly matching Release or skips it.

Watch out for one behaviour. A **partial download** (missing tracks) caps the match at "medium", so with `-q` it is **skipped**. That fits "stays in staging with a Flag". It also bears on the open question about partial and failed downloads in #1.

Grouping follows the importer's assumption that "any directory with music files in it is interpreted as a separate album" ([tagger guide](https://beets.readthedocs.io/en/stable/guides/tagger.html)). One Release per staging subfolder therefore fits naturally.

### Driving it as a library rather than a CLI

- `beets.importer.session.ImportSession` is the extension point. Its docstring says: "Subclasses should implement methods to communicate with the user or otherwise make decisions." The abstract hooks are `choose_match(task)`, `choose_item(task)` and `should_resume(path)`. `get_duplicate_action()` reads `duplicate_action` from config. ([source: beets/importer/session.py](https://github.com/beetbox/beets/blob/master/beets/importer/session.py))
- A Python MCP server could subclass it. `choose_match` would then see each candidate's distance and its missing and extra tracks, and could return structured results such as "matched", "weak match: Flag" or "missing tracks". That is richer than parsing CLI output.
- The internals are **not a documented public API**. The developer docs say they are "aimed at giving an overview of the architecture… It doesn't exhaustively document the API" ([dev/library](https://beets.readthedocs.io/en/stable/dev/library.html)). Embedding beets means pinning a version. The CLI is the stable surface.
- Without Python on our side, the only option is to shell out to the `beet` CLI.

### What beets wants to own

- **A SQLite library DB.** `library` is "Path to the beets library file" and defaults to `library.db` next to the config. `directory` is where files are copied or moved to ([config](https://beets.readthedocs.io/en/stable/reference/config.html)). The importer always imports *into* a `Library` ([session.py](https://github.com/beetbox/beets/blob/master/beets/importer/session.py)). None of the docs describe a DB-less mode.
- **Its own config** (YAML via `confuse`). It can be pointed elsewhere with `-c` and `-l`. The MCP server would generate or own a beets config, or ask the user to supply one.
- What this means for us:
  - The DB stores absolute paths. If the Library is an NFS or SMB mount, the DB is only valid where the mount path matches.
  - Edits made outside beets (in Picard or a file manager) make the DB stale. `beet update` re-syncs it.
  - The DB is a ready-made index for duplicate checks, but it is a second source of truth next to the files.

### Layout template

- Path formats: `$field` plus functions such as `%if`, `%ifdef`, `%first`, `%asciify`, `%title` and `%aunique` ([pathformat](https://beets.readthedocs.io/en/stable/reference/pathformat.html)).
  - The `inline` plugin adds Python-defined fields.
  - The `the` plugin adds `%the{}`.
  - Available fields include `genre`, `albumartist`, `year` and `mb_albumid`.
- Defaults are `default: $albumartist/$album%aunique{}/$track $title`, `comp: Compilations/…` and `singleton: Non-Album/$artist/$title`. Query-conditioned paths such as `albumtype:soundtrack` are matched in order ([config](https://beets.readthedocs.io/en/stable/reference/config.html)).
- `replace` (regex filename sanitisation) and `max_filename_length` are built in ([config](https://beets.readthedocs.io/en/stable/reference/config.html)).
- So `genre/artist/release` becomes `$genre/$albumartist/$album%aunique{}/$track $title`. **The user's layout template would be written in beets' syntax.** That works, but it ties the template language to beets.

### Genres: lastgenre vs. MusicBrainz

- **MusicBrainz plugin** `genres: yes` fills `genre` from the release and release group, "sorted by the total number of votes". `genres_tag: genre|tag` picks curated genres or all folksonomy tags ([musicbrainz plugin](https://beets.readthedocs.io/en/stable/plugins/musicbrainz.html)). The docs mention no vote threshold, and the counts are not kept. The **thin-genre Flag** ("no genre with ≥ N votes") therefore can't be decided from beets' output alone.
- **lastgenre** uses Last.fm tags, not MusicBrainz ([lastgenre](https://beets.readthedocs.io/en/stable/plugins/lastgenre.html)). It has:
  - a whitelist;
  - a canonicalisation tree that maps sub-genres to broader whitelisted ones (conceptually the same as our "fit into configured top-level genres");
  - `count`, `min_weight`, `prefer_specific`, `source: album|artist|track`, `force` and `keep_existing`.

  It conflicts with the map's decision ("MusicBrainz first; most-voted MusicBrainz genre"), so it would at most be an optional fallback.
- The MusicBrainz API returns the **vote counts**. A live lookup of `/ws/2/release/<mbid>?inc=genres+release-groups&fmt=json` gives `genres: [{name, id, count}]` on both the release and the `release-group`. In the sample, release-group genres had counts from 1 to 44 while the release itself had a single genre with count 1. The thin-genre rule should therefore look at the **release group** genres, not only the release. ([MusicBrainz API](https://musicbrainz.org/doc/MusicBrainz_API); verified with a live call)
- **Practical approach with beets:** the MCP server makes its own MusicBrainz call for genres and counts. It decides the top-level genre or raises a Flag, then passes `--set genre=…`. The beets genre plugins stay off.

### Duplicates

- `duplicate_action`: `skip | keep | remove | merge | upgrade | ask` (default `ask`, which `-q` can't answer, so set it explicitly).
- `duplicate_keys` defaults to `album: albumartist album`. The docs note that with MusicBrainz data, "Albums with different MusicBrainz release IDs will therefore not be considered duplicates". ([config](https://beets.readthedocs.io/en/stable/reference/config.html); implemented in `ImportTask.find_duplicates` in [tasks.py](https://github.com/beetbox/beets/blob/master/beets/importer/tasks.py))
- This only checks the beets DB, which covers the Library. The map's *pre-download* check (Library **and** staging) still needs our own query, for example `beet ls mb_albumid:<id>` plus a staging scan.

### Formats and cover art

- Tags are written through **MediaFile**, built on Mutagen. It supports MP3 (ID3), AAC/M4A (iTunes), FLAC, Ogg, Monkey's Audio, WavPack and Musepack, and embeds images the standard way for each format (METADATA_BLOCK_PICTURE for Vorbis comments) ([mediafile](https://mediafile.readthedocs.io/en/latest/)). Mutagen itself also covers Ogg Opus ([mutagen](https://mutagen.readthedocs.io/en/latest/)). This covers every format that comes up on Soulseek: FLAC, MP3, M4A and Ogg/Opus.
- **fetchart** has these sources, in order: `filesystem coverart itunes amazon albumart`. `coverart` is the Cover Art Archive, matched by release or release group. It saves `cover.jpg` (configurable with `art_filename`) in the album folder. **embedart** embeds the image in the files. ([fetchart](https://beets.readthedocs.io/en/stable/plugins/fetchart.html))

---

## 2. Direct: MusicBrainz API + a tag library

**MusicBrainz and Cover Art Archive APIs:**

- MusicBrainz:
  - Release lookup: `/ws/2/release/<MBID>?inc=recordings+artist-credits+genres+tags+release-groups+media+labels`.
  - Hard limit of **1 request/second** per client, and a meaningful **User-Agent** is required ([API doc](https://musicbrainz.org/doc/MusicBrainz_API), [rate limiting](https://musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting)).
  - Genre `count`s are included (see above).
- Cover Art Archive:
  - `/release/{mbid}/front`, `/front-250|500|1200`, `/release-group/{mbid}/front` and a JSON listing.
  - There is currently no rate limit ([CAA API](https://musicbrainz.org/doc/Cover_Art_Archive/API)).

**Tag libraries:**

| Library | Lang | Write? | FLAC / MP3 / M4A / Ogg / Opus | Licence | Notes |
|---|---|---|---|---|---|
| [mutagen](https://mutagen.readthedocs.io/en/latest/) | Python | yes | all | GPL-2.0+ | No deps outside the stdlib. Low-level; per-format tag keys. |
| [mediafile](https://mediafile.readthedocs.io/en/latest/) | Python | yes | all | MIT | beets' unified field layer over mutagen. Usable on its own. |
| [node-taglib-sharp](https://github.com/benrr101/node-taglib-sharp) | TS/JS | yes | all (Xiph comments for FLAC/OGG/OPUS, ID3v2, MP4) | LGPL-2.1+ | Port of TagLib#. npm 6.0.3. Pure JS deps (`iconv-lite`, `os-locale`, `uuid`). |
| [music-metadata](https://github.com/Borewit/music-metadata) | TS/JS | yes, **since Nov 2026** | all ("Ogg writing supports single Vorbis or Opus streams only"; "MP4 writing requires non-fragmented… files") | MIT | Excellent reader, and reads Picard's MusicBrainz tags. Writing was added in PR "Add writing metadata to audio files" (merged 2026-11-10). v13.0.0 (2026-11-25) already broke the API. Too young to rely on. |
| [musicbrainz-api](https://www.npmjs.com/package/musicbrainz-api) | TS/JS | n/a | n/a | MIT | MusicBrainz client (npm 2.0.1). |

**What has to be built by hand** (all of which beets already has):

1. **Track matching:** assign each staged file to a Track on the known Release.
   - Use track numbers, disc numbers, titles and durations, and handle multi-disc releases.
   - Detect missing or extra files and decide what counts as a weak match. This is the hard part, and it matters a lot for messy Soulseek folders.
2. **Tag mapping:** write the MusicBrainz fields (artist credits, album artist, sort names, `MUSICBRAINZ_*` IDs, dates, media, label and catalogue number) with the right native key for each format. Picard's [tag mapping](https://picard-docs.musicbrainz.org/en/v3.0/appendices/tag_mapping.html) is the de-facto reference.
3. **Path templating:** write or choose a template language, then handle filename sanitisation, length limits, collisions and disambiguation (like `%aunique`).
4. **File operations:** move or copy across filesystems (staging and Library may be different mounts), roll back when something fails, and clean up empty directories.
5. **Cover art:** fetch from CAA, fall back to a local `cover.*` file, embed it and/or save it as `cover.jpg`.
6. **Duplicate index:** scan Library tags for `MUSICBRAINZ_ALBUMID`, or keep our own index.
7. **Rate limiting and caching** for MusicBrainz.

Benefits:

- No foreign DB or config.
- The template language is our own.
- It can be in the same language as the rest of the MCP server.
- Each step returns exactly the structured results the tools need, so raising Flags is easy.

---

## 3. MusicBrainz Picard

- **It is a GUI application (PyQt).** Automation works by sending commands to it:
  - `picard -e COMMAND` runs commands at start-up ([CLI options](https://picard-docs.musicbrainz.org/en/v3.0/appendices/command_line.html)).
  - The commands are `LOAD`, `CLUSTER`, `LOOKUP`, `SAVE_MATCHED`, `SAVE_MODIFIED`, `QUIT [force]`, `FROM_FILE` and others ([executable commands](https://picard-docs.musicbrainz.org/en/v3.0/usage/exec_commands.html)).
  - Since 2.9, a second launch passes its files and `-e` commands to the already-running instance ([command processing](https://picard-docs.musicbrainz.org/en/v3.0/usage/command_processing.html)).
- **There is no documented headless mode.** None of the docs pages describes one, and `SHOW` exists to raise the window. Community threads asking for a pure-CLI mode found no answer ([forum](https://community.metabrainz.org/t/automating-executing-musicbrainz-picard-from-command-line/531226)).
- Running it on a server would need a display (Xvfb or similar). Nothing comes back to the caller except logs (`WRITE_LOGS`), so the MCP server couldn't learn *why* a match failed in order to raise a Flag.
- Strengths:
  - Its tagger script language and file naming script are a good layout template engine.
  - Plugins are written in Python.
  - Its tag mapping is the reference implementation.
  - Its formats cover everything relevant (it uses mutagen).

  None of that is usable from a client-driven tool server.
- **Verdict:** not a fit as the engine. At most, it is the tool the *user* opens to curate a Flagged Release by hand.

---

## Comparison

| | beets | Direct (MB API + tag lib) | Picard |
|---|---|---|---|
| Runtime | Python (embed) or any language via `beet` CLI | Same language as the MCP server | Qt GUI app |
| Non-interactive, pinned to MBID | Yes: `-q --search-id` | Yes (we write it) | Only via `-e` to a GUI instance, no structured result |
| File→track matching | Mature (distance, missing/extra tracks) | **Build it** | Mature, GUI-bound |
| Formats (FLAC/MP3/M4A/Ogg/Opus) | All (mediafile/mutagen) | All with mutagen or node-taglib-sharp | All |
| Cover art | fetchart (CAA first) + embedart | Build it on the CAA API (simple) | Built in |
| Layout template | beets path formats (powerful, beets syntax) | Our own (must build) | Picard naming script |
| Genre + thin-genre Flag | Needs our own MB call for counts; pass via `--set` | Native (we have counts) | n/a |
| Duplicates | `duplicate_action`/`duplicate_keys` against its DB | Our own scan/index | n/a |
| Owns state | SQLite DB + YAML config | Nothing extra | Its config |
| Storage-agnostic fit | OK (plain paths), but DB pins absolute paths | Best | n/a |
| Flags / structured results | Via `ImportSession` subclass (Python) or log parsing (CLI) | Native | Poor |

## Recommendation (input to #6, not the decision)

**beets is the strongest engine, provided the MCP server is written in Python and embeds it.** Use a small `ImportSession` subclass:

- run with `--search-id`-style pinning to the known Release MBID;
- quiet mode with `quiet_fallback: skip`;
- `duplicate_action` set explicitly;
- path formats as the user's layout template;
- fetchart (with `coverart` first) and embedart for cover art.

The MCP server itself keeps two jobs: the MusicBrainz genre lookup with vote counts (top-level genre fitting and the thin-genre Flag, injected with `--set genre=`), and the pre-download duplicate check. This reuses the hardest parts: file-to-track matching, per-format tag mapping, sanitised path templating and art.

Costs to accept:

- A beets library DB and a beets config managed by the MCP server.
- Pinning a beets version, because its internals are not a stable API.
- Layout templates written in beets syntax.

**If the language decision lands on TypeScript, choose Direct.** Use the MusicBrainz API, CAA and **node-taglib-sharp** for writing; music-metadata's writer is weeks old. Shelling out to `beet` would add a second runtime and give us only log or exit-code results. Budget for building track matching and the path template engine, which are the bulk of the work.

**Do not use Picard as the engine:** it has no headless mode and gives no structured results.

Questions to settle in #6:

1. Should the server's language follow from this choice (Python plus beets), or the other way round?
2. Is a beets-owned SQLite DB acceptable on a storage-agnostic Library, and where does it live?
3. Are beets path-format syntax templates acceptable as the public config surface?
4. Should partial Releases be skipped with a Flag, which is beets' default under `-q`, or imported anyway?
