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
- **Fields or `query`:** recording or release search, filtered to `status:official AND primarytype:album` with secondary types excluded. Ties at score 100 are common. Pick a Release group, asking with a Release group choice when more than one remains, then browse its Releases (`release?release-group=…&inc=artist-credits+labels+media+recordings+release-groups&limit=100`; recordings give the per-track lengths edition completeness needs, labels and the Release group the tags).
- **Single Track:** resolve the recording to its Releases the same way. The Track is still filed under its Release.
- **Missing vs. no match:** an empty search does **not** prove absence. Retry with looser queries (unquoted, `dismax=true`), then browse the artist's Release groups. Only then is the Release missing.
  - A 400 on a search means the query is malformed (free text with stray Lucene syntax): that search finds nothing and the looser ones still run. In the unquoted search, `AND`, `OR` and `NOT` in a name are quoted so they read as words.
  - `dismax` can't take the official-album filter, so it is applied to what comes back, paging on (up to 4 pages) while a page holds no official album.
  - The unquoted search is skipped for a free-text `query` alone (it would repeat the exact one), and the artist browse needs both an artist and a release. Artists tied at the top score are each browsed (up to 5), so their matching Release groups become a Release group choice like any other tie.
  - The `missing-release` result names the searches that actually ran.
- **Missing from MusicBrainz:** check Discogs ([`external-apis.md`](external-apis.md)) if a token is set, then MusicBrainz's URL lookup for that Discogs URL (if it resolves, MusicBrainz has it after all). Otherwise raise a `missing-release` Flag and **download nothing**. Without a Discogs token, the result says no Discogs check ran and the model may search the web; it can save what it finds with `set_elsewhere_url`. The model can offer a **missing-release override**: an unchecked download (no completeness check); the staged folder then becomes the Flag's subject.

## 4. Search

- Search text: `"<artist> <release title>"` with punctuation removed. If nothing qualifies, one retry with `"<release title> <year>"`.
- Single Track: `"<artist> <track title>"` first, then the album query.
- slskd search is start → poll until complete → fetch responses ([`external-apis.md`](external-apis.md)).

## 5. Rank

Ranking is fixed code in the server; the model only passes the result on.

### Candidates

A **Candidate** is one Soulseek user's folder: files grouped by parent directory. When the tracklist has more than one medium, disc subfolders (`CD1/`, `CD2/`) are merged under their shared parent.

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
