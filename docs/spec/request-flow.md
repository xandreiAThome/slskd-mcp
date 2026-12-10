# Request flow

From [MusicBrainz API: resolving releases, genres, and rate limits](https://github.com/xandreiAThome/slskd-mcp/issues/3), [Choosing a download candidate from Soulseek results](https://github.com/xandreiAThome/slskd-mcp/issues/7), [Saving and retrying Flags and Unavailables](https://github.com/xandreiAThome/slskd-mcp/issues/11) and [Config shape and loading](https://github.com/xandreiAThome/slskd-mcp/issues/13).

The steps for one `request_release` item, in order. Any step can stop with a result or a `needs_choice` ([`tools.md`](tools.md)); `choose` resumes at the same step.

1. **Resolve** the Release (or Track) in MusicBrainz.
2. **Genre:** decide the Top-level genre and check for a thin genre ([`genres.md`](genres.md)).
3. **Duplicate check** against the Library, Staging and Downloads ([`duplicates.md`](duplicates.md)).
4. **Search** Soulseek through slskd.
5. **Rank** Candidates and check completeness.
6. **Confirm** (default) or queue the top Candidate (`auto_download`).
7. **Queue** the Download ([`downloads.md`](downloads.md)).

## 1. Resolve

- **`mbid` or MusicBrainz URL:** look it up directly. Release lookups use `inc=recordings+media+release-groups+genres` for the tracklist, per-track lengths and the Release group's genres in one call. A 404 is unknown; a 400 is malformed.
- **Fields or `query`:** recording or release search, filtered to `status:(official OR "pseudo-release") AND primarytype:(album OR ep OR single)` (keeping `Bootleg`, `Promotion`, `Broadcast` and `Other` excluded; when picking a target Release from a Release group, `Official` is preferred over `Pseudo-Release`, then `[musicbrainz].preferred_countries` (default `["XW"]`) in order, then `language == "eng"`, then `script == "Latn"`). Pick a Release group, asking with a Release group choice when more than one remains, then browse its Releases (`release?release-group=…&inc=artist-credits+labels+media+recordings+release-groups+genres&limit=100`; recordings give the per-track lengths edition completeness needs, labels and the Release group the tags, genres the Top-level genre).
  - **Scores don't mean a match.** MusicBrainz normalises scores so a search's best hit is always 100, and its looser searches nearly always return something. Names are compared casefolded, with "&" read as "and" and punctuation removed ("matches" below).
  - **Exact fielded search** (`release:"…" AND artist:"…"`): taken at its word, but kept to the Release groups that **match** the request (below) when any do, else all of them. The Release groups at the top score are the result; ties at 100 are common (Weezer's self-titled albums are a 7-way tie) and become a Release group choice. Matching drops the noise in a tie: for Genesis's "Genesis", Génesis's "Génesis" and Genesis's "From Genesis to Revelation" also score 100, and only Genesis's "Genesis" is kept.
  - **Any other search** (unquoted, `dismax`, or any search for a free-text `query`): a Release group counts only if it **matches** the request: its title and artist each match the named `release` and `artist`; for a `query`, its title and its artist both appear in the query as whole words (or the query is just the title). The best-scored matching Release groups are the result, wherever MusicBrainz ranked them; ties are asked about.
  - **Close matches** are asked about, never picked: when nothing matches, the Release groups whose title and artist each come within a 0.8 similarity (difflib ratio) of a fielded request, as a misspelling would ("Radiohed" / "Radiohead"), up to 5, become a Release group choice even when there is only one. When `artist` is omitted (`release`-only or `query`), Release groups whose title contains the searched text as whole words (e.g. a title with a franchise prefix or `(Original Game Soundtrack)` suffix) are also offered as close matches (up to 5).
  - Otherwise the search found nothing, and the next one runs.
  - A searched Release group has no release date: a search lists Releases, whose dates belong to single editions (the earliest matching OK Computer was a 2009 reissue). Its `disambiguation` (e.g. "Blue Album") tells same-titled Release groups apart instead. Only the artist browse gives a `first_release_date`.
- **Single Track:** recording search, the same three searches in order. Every recording whose title matches the Track and whose credit is, or starts with, the artist (so "feat." and "with" credits count) is the song; scores don't tell them apart, since a live or karaoke take often outscores the studio one. The Release group comes from:
  1. each such recording's Release groups credited to the artist (a Various Artists compilation is not the artist's Release), preferring `Album` > `EP` > `Single`, and within each primary-type tier preferring no secondary types over secondary types (`Live`, `Compilation`, etc.);
  2. the recordings without a disambiguation (MusicBrainz marks live, karaoke, demo and video takes), if any are left;
  3. of those, the recording on the most Releases: the studio recording. When `artist` is omitted, each matching artist's most-released recording is kept (ordered by release count, up to 5 Release groups), so multiple artists become a Release group choice while a single exact match proceeds straight to Soulseek.

  Karma Police resolves to OK Computer, Smells Like Teen Spirit to Nevermind, Bohemian Rhapsody to A Night at the Opera. When no recording matches, close ones (as above) are asked about. The Track is still filed under its Release.
- **Missing vs. no match:** an empty search, or one with no match, does **not** prove absence. Retry with looser queries (unquoted, `dismax=true`), then browse the artist's Release groups, then — when `artist` and a title (`release` or `track`) were both given — run a **title-only fallback** without `artist`. For Releases, the title-only fallback also accepts franchise-prefixed titles containing the requested release title as whole words (e.g. `"Genshin Impact - Realm of Tranquil Eternity"` for `release="Realm of Tranquil Eternity"`). Title-only fallback hits are always returned as a Release group choice (up to 5) so the user confirms them. Only when every applicable search comes up empty is the Release missing.
  - Every search term is escaped, a free-text `query` included, so none of it reads as Lucene syntax: MusicBrainz answers stray syntax with a 200 of unrelated hits, never a 400 ("AC/DC: Back in Black" read `AC/DC:` as a field and found albums titled "AC/DC"). In the unquoted search and the query, `AND`, `OR` and `NOT` are quoted so they read as words. A 400 is not expected; should one come, that search finds nothing and the looser ones still run.
  - `dismax` can't take the status/primary-type filter, so it is applied to what comes back, paging on (up to 4 pages) while a page holds no eligible Release.
  - The unquoted search is skipped for a free-text `query` alone (it would repeat the exact one), and the artist browse needs both an artist and a release. Artists tied at the top score are each browsed (up to 5); their Release groups titled as the request names become a Release group choice like any other tie.
  - The `missing-release` result names the searched fields (e.g. `artist="…", release="…"`) and the searches that actually ran.
- **Missing from MusicBrainz:** check Discogs ([`external-apis.md`](external-apis.md)) if a token is set, then MusicBrainz's URL lookup for that Discogs URL (if it resolves, MusicBrainz has it after all). Otherwise raise a `missing-release` Flag and **download nothing**. If the client has web access, it should search `musicbrainz.org` directly for the Release URL or MBID and retry `request_release` with `mbid` before telling the user it is missing or offering the unchecked Soulseek override. Without a Discogs token, the result says no Discogs check ran and the model may search the web; it can save what it finds with `set_elsewhere_url`. With user approval, the model can run a **missing-release override** via `manage_pending` `download_override` on the Flag: an unchecked download (no completeness check, merging disc subfolders such as `CD1/`, `Disc 1/`, `Disc 1 - Title/`, `CD 2 — Title/` under their shared parent into one Candidate); the staged folder then becomes the Flag's subject.

## 4. Search

- Search text: `"<artist> <release title>"` with punctuation removed, stopping at the first query that yields a qualifying Candidate. If nothing qualifies, the next Search text is tried, in this order: `"<release title> <year>"`, `"<artist> <release group title>"`, `"<release group title> <year>"`, Latin-only parts of mixed-script titles, and — for long queries (5+ words) — a short Search text of artist surnames plus up to 3 distinctive title words.
- Single Track: `"<artist> <track title>"` first, then the album query.
- Missing-release override: `"<artist> <title>"` first, then — for long queries — the short Search text, stopping at the first query that yields a qualifying folder. No year, Release group or Latin-only texts: there is no Release to take them from.
- slskd search is start → poll until complete → fetch responses ([`external-apis.md`](external-apis.md)).

## 5. Rank

Ranking is fixed code in the server; the model only passes the result on.

### Candidates

A **Candidate** is one Soulseek user's folder: files grouped by parent directory. When any checked edition has more than one medium, disc subfolders (`CD1/`, `CD2/`, `Disc 1 - Title/`, `CD 2 (Bonus)/`, …) are merged under their shared parent.

### Quality tiers

`download.quality` is an ordered list of built-in tier names: `flac-24`, `flac`, `mp3-320`, `mp3-v0`, `mp3-256`, `aac-256`, `ogg`.

- `flac` is FLAC at 16-bit or lower; `flac-24` is FLAC above 16-bit, at any sample rate.
- List order is the user's preference. A tier left out of the list is **rejected**.
- A Candidate's tier is its **worst** file, by the user's list order.
- FLAC whose bit depth is still unknown after the full listing counts as `flac`, is shown as `FLAC ?-bit`, and ranks below known Candidates in the same tier.

### Completeness against the MusicBrainz tracklist

- The audio file count equals the track count.
- Every file with a known length is within ±`duration_tolerance` s (default 5) of its track; files without a length are allowed.
- cue, log, image and nfo files are fine; extra **audio** files disqualify the Candidate.
- Search can miss files, so the top 3 Candidates per tier get a full folder listing, stopping at the first that passes.

### Editions

A Candidate is checked against **every Release in the Release group**. If it completely fits a different Release, the target switches to that Release and the result says so. If the user named an edition, it must match exactly. A Release MBID names an edition, so a request by `mbid` never switches, and its Release group isn't browsed.

### Order

Quality first, strictly. Within the best tier that has a complete Candidate: free upload slot, then shortest queue, then fastest upload speed.

### Nothing qualifies

The Release is marked **Unavailable** with the best near-miss (e.g. "lowest tier was mp3-192", "11/14 tracks"). There is no automatic fallback to rejected tiers. The user can accept the near-miss through a near-miss choice, once; config never changes.

## 6. Confirm

Confirm-first is the default; `auto_download: true` queues the top Candidate and reports it afterwards. The Candidate choice shows the recommended Candidate plus the ranked top `shortlist_size` (default 5), each with:

- **quality:** lossless as format + bit depth + sample rate (`FLAC 16-bit / 44.1 kHz`); lossy as format + bitrate + CBR/VBR (`MP3 320 CBR`); a mixed folder shows its worst file;
- **completeness:** `14/14`, the largest duration gap, any extras;
- **uploader:** username, free slot, queue length, speed;
- **size**, **folder path**, any **edition switch**;
- the **target path** (e.g. `→ Rock/Radiohead/OK Computer (1997)`) and any thin-genre Flag.

## Single Track

Only that one file is downloaded, from a folder whose tracklist matches its Release. It is filed inside that Release's folder.
