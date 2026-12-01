# MusicBrainz API: resolving releases, genres, and rate limits

Research for issue #3. Question: what can the MusicBrainz web service (`/ws/2`) tell us for finding the right **Release**, tagging it, and checking genres?

Sources:

- [MB-API] MusicBrainz API overview: https://musicbrainz.org/doc/MusicBrainz_API
- [MB-SEARCH] Search: https://musicbrainz.org/doc/MusicBrainz_API/Search
- [MB-RATE] Rate limiting: https://musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting
- [MB-GENRE] Genre: https://musicbrainz.org/doc/Genre (list: https://musicbrainz.org/genres)
- [MB-FOLK] Folksonomy tagging: https://musicbrainz.org/doc/Folksonomy_Tagging
- [LIVE] Read-only calls made against `https://musicbrainz.org/ws/2` on 2026-12-01 with `User-Agent: slskd-mcp-research/0.1`. Example entities: release group "OK Computer" `b1392450-e666-3926-a536-22c65f834433`, recording "Paranoid Android" `9f9cf187-d6f9-437f-9d98-d59cdbd52757`.

## TL;DR

- **Reads need no account or token.** Only `user-*` includes and writes need auth [MB-API]. Every request must send a meaningful User-Agent: `App/Version ( contact )` [MB-RATE].
- **Rate limit: about 1 req/s per IP on average.** Going over it returns **HTTP 503** and *all* your requests are declined until your rate drops [MB-RATE]. We still got 503s at about 1 req/s while the server was busy [LIVE], so the client needs a serialized queue (>=1 s spacing) **plus retry with backoff on 503**.
- **Genres have vote counts.** `inc=genres` returns `[{id, name, disambiguation, count}]` [LIVE]. `count` is the net score of up- and downvotes; a tag is shown only while that total is positive [MB-FOLK]. This is what the thin-genre Flag rule ("no genre with >= N votes") can use.
- **Genres sit mostly on the Release group and artist, not the Release.** The OK Computer Release had `genres: []`, while its Release group had 14 genres (top: alternative rock 28, art rock 15, rock 13), and Radiohead (artist) had alternative rock 43, art rock 30 [LIVE]. Use this fallback order: Release group, then artist (Release and recording optional).
- **Genres are a subset of tags.** A genre is a tag whose name is on the curated genre list. `inc=tags` returns every tag, genres included; `inc=genres` returns only the genre-list ones [MB-API][MB-GENRE].
- **Track to Release:** recording search returns many recordings that tie at score 100 (compilations, live, remasters). Filter in the query (`status:official AND primarytype:album`, exclude secondary types) and then pick a Release group. Then list its Releases (editions) with browse `release?release-group=…&inc=media`.
- **"Not in MusicBrainz" vs "didn't match":** a lookup by unknown MBID gives **404**, a malformed MBID gives **400**, and a search with no hits gives **200 with `count: 0`** [LIVE]. An empty search alone can't prove absence. Try looser queries (drop quotes, use `artistname`, `dismax=true`) before Flagging.

## 1. Request types

From [MB-API]:

- **Lookup** `GET /ws/2/<entity>/<mbid>?inc=…`: one entity plus included sub-resources. Linked lists in a lookup are **capped at 25** (e.g. a recording lookup with `inc=releases` returned exactly 25 releases [LIVE]).
- **Browse** `GET /ws/2/<entity>?<linked-entity>=<mbid>&limit=&offset=`: all entities linked to another one. This is the only request type that pages: `limit` defaults to 25 and goes up to 100 [MB-API]. Use it when the 25 cap matters, e.g. `release?release-group=<rgid>&inc=media&limit=100` returned all 39 OK Computer Releases [LIVE].
- **Search** `GET /ws/2/<entity>?query=<lucene>&limit=&offset=`: `limit` from 1 to 100 (default 25). Full Lucene syntax; `dismax=true` switches to the simpler mode that escapes special characters [MB-SEARCH]. Each hit has a `score` (0–100), and the response has a total `count` [MB-SEARCH][LIVE].
- JSON: `fmt=json` or `Accept: application/json` (`fmt` wins if both are set) [MB-API].

## 2. From Track + artist to candidate Releases

**Recording search** (`/ws/2/recording?query=…`). Its fields include `recording`, `artist`, `artistname`, `arid`, `release`, `reid`, `rgid`, `status`, `country`, `date`, `format`, `primarytype`, `secondarytype`, `dur` (ms), `qdur`, `tnum`, `tracks`, `isrc`, `firstreleasedate` and `video` [MB-SEARCH]. Each hit includes its `length` (ms) and embedded `releases`, and each of those has `release-group.primary-type` / `secondary-types`, `date`, `country`, `track-count` and `media` [LIVE].

What we observed [LIVE]:

- `recording:"Paranoid Android" AND artist:Radiohead` gave 355 hits. The first was a live bootleg.
- Adding `AND status:official AND primarytype:album` cut it to 18, but the top 5 still all scored 100 and included compilations ("Indie Anthems 2", "Now That's What I Call Music! 5"), a live album, and a 2009 OK Computer reissue.
- **Score alone does not pick the canonical Release.** We have to rank candidates ourselves: prefer `primary-type` Album/EP/Single with no `secondary-types` (Compilation, Live, Soundtrack, etc.), `status` Official, and the earliest `date`, unless the user names something else. A secondary-type filter can also go in the query: `AND NOT secondarytype:*` or `-secondarytype:*` (the docs say `-field:*` matches a missing field [MB-SEARCH]).
- One studio recording can be on dozens of Releases; a recording lookup with `inc=releases` caps at 25, so use browse `release?recording=<mbid>&limit=100` to get them all.

**Release group search** (`/ws/2/release-group?query=releasegroup:"…" AND artist:…`) is the cleaner route when the album is known. `"OK Computer" AND artist:Radiohead` gave a single score-100 hit with `count` (number of Releases) 39 [LIVE]. Fields: `releasegroup`, `artist`, `arid`, `primarytype`, `secondarytype`, `status`, `releases` (count), `firstreleasedate`, `tag` [MB-SEARCH].

**Choosing among editions (Releases).** The **Release** search accepts `release`, `artist`, `rgid`, `status`, `primarytype`, `secondarytype`, `format`, `country`, `date`, `tracks` (total), `tracksmedium`, `mediums`, `barcode`, `catno` [MB-SEARCH]. Each Release result has `date`, `country`, `track-count`, `media[].format`, `status` and `barcode` [LIVE]. For example, OK Computer has 39 Releases: US CD 1997-07-01, JP CD 1997-05-21, GB Cassette 1997-06-16, and so on [LIVE]. A downloaded folder's track count and durations (and a barcode or catalog number if the files carry one) are what narrow it to one edition; see §3.

## 3. Tracklists for completeness checks

Use a Release lookup: `GET /ws/2/release/<mbid>?inc=recordings+media+artist-credits+release-groups&fmt=json`. It returns `media[]` with `position`, `format`, `track-count` and `tracks[]`. Each track has `number`, `position`, `title`, `length` (ms) and a `recording` (with its own `id` and `length`) [LIVE][MB-API]. For example, OK Computer US CD: 1 medium, CD, 12 tracks, "Airbag" 284400 ms, "Paranoid Android" 383493 ms [LIVE].

- A completeness check is then: number of files == sum of `media[].track-count`, and each file's duration is within a few seconds of the matching track's `length`.
- `inc=media` alone (e.g. on a browse) gives per-medium track counts and formats without full tracklists [MB-API]. That is cheap enough for pre-filtering editions by track count.
- `length` can be null for some tracks (it isn't always entered), so the duration check must tolerate missing values.

## 4. Genres

**What they are.** Genres are part of the tag system: tags whose names are on the curated [genre list](https://musicbrainz.org/genres) are "automatically read and presented as genres" [MB-GENRE]. Users vote on them like any tag (upvote, downvote, or add a new one) [MB-GENRE]. Adding a tag counts as an upvote, and "the total of votes has to be positive for the tag to be displayed" [MB-FOLK].

**Includes** [MB-API]:

| `inc=` | Returns | Auth |
|---|---|---|
| `genres` | All genres on the entity, each with `count` | no |
| `tags` | All tags, genres included, each with `count` | no |
| `user-genres` / `user-tags` | Only the authenticated user's own | **yes** |
| `genre-rels` | Relationships *between genres*, not an entity's genres | no |

**Vote counts are exposed.** The JSON shape is `{"id": "<genre mbid>", "name": "alternative rock", "disambiguation": "", "count": 28}` [LIVE]. The docs don't define `count` exactly; going by [MB-FOLK] it is the net vote total (always >= 1 when shown). The list is **not sorted by count** (it came back alphabetically) [LIVE], so the client must sort it. Downvotes can't be seen separately.

**Which entity carries them.** Lookups accept `genres`/`tags` on the core entities (artist, release group, release, recording, label, work, etc.) [MB-API]. In practice [LIVE]:

| Entity (OK Computer / Radiohead) | Genres |
|---|---|
| Release (US CD) | none |
| Release group | 14 genres; top: alternative rock 28, art rock 15, rock 13 |
| Recording "Paranoid Android" | alternative rock 12, art rock 3, progressive rock 2, ... |
| Artist Radiohead | alternative rock 43, art rock 30, ... |

- Editors tag the **Release group** (the abstract album), not each edition. So "most-voted genre for a Release" should read the Release group. Fall back to the artist when the Release group has none or is thin.
- One call is enough: `release/<mbid>?inc=release-groups+genres` puts `genres` both on the Release and on the nested `release-group` object [LIVE]. Artist genres need `inc=artist-credits+genres`, or a separate artist lookup.
- **Thin-genre Flag rule** (map #1): "no genres" = empty `genres` on the Release group (after any fallback the config allows). "No genre with >= N votes" = `max(count) < N`. Real counts are small: a hugely popular album's top genre has only 28 votes, and most genres on it have 1–4. So N should default low (around 2–3) and be set in config.
- **Free-form tags** (`inc=tags`) also hold non-genre noise ("1997", "5+ wochen", "alienation") [LIVE]. Use `genres`, not `tags`, unless we deliberately want tags as extra hints for the model.

## 5. Rate limits, User-Agent, auth

From [MB-RATE]:

- **Per IP: about 1 request/second on average.** "If you exceed the rate, all your requests will be declined" until it drops. The global limit is about 300 req/s across all clients.
- Requests with no User-Agent or a generic one (`Java`, `Python-urllib`, Apache HttpClient, etc.) are throttled as anonymous, about 50 req/s shared *across all such clients*. Rules are checked in this order: User-Agent, then IP, then global.
- **User-Agent is required** and should identify the app and a contact: `MyAwesomeTagger/1.2.0 ( me@example.com )`. For an open-source tool, make the contact part of config (or default it to the project URL).
- Going over the limit returns **HTTP 503**. Live responses also carry `x-ratelimit-limit`, `x-ratelimit-remaining` and `x-ratelimit-reset` headers [LIVE]. We got a 503 with `{"error": "The MusicBrainz web server is currently busy. Please try again later."}` several times even with 1.2–1.5 s spacing [LIVE], so a 503 can also mean the server is overloaded. Plan for a single serialized request queue at <= 1 req/s, retry with exponential backoff on 503, and few calls per resolution (prefer one Release lookup with several `inc` values over many small calls).
- "We may change the blocking/throttling rules at any time" [MB-RATE].
- **Auth:** none for reads. OAuth2 (or deprecated digest auth, to be removed August 2027) is only needed for `user-tags`, `user-genres`, `user-ratings`, `user-collections` and for submitting data [MB-API]. slskd-mcp doesn't write to MusicBrainz (map #1, out of scope), so **no account is needed**.

## 6. "Not in MusicBrainz" vs "search didn't match"

Observed status codes [LIVE]:

| Case | Response |
|---|---|
| Lookup of a well-formed but unknown MBID | `404` `{"error":"Not Found"}` |
| Lookup with a malformed MBID (e.g. all zeros) | `400` `{"error":"Invalid mbid."}` |
| Search with no hits | `200` `{"count":0,"releases":[]}` |
| Rate-limited / busy | `503` `{"error":"The MusicBrainz web server is currently busy..."}` |

- A 404 is definitive only for an MBID we already had (e.g. read from existing tags). Merged entities redirect to the surviving MBID; deleted ones 404.
- An empty search is **not** proof that something is absent: the cause could be spelling, diacritics, artist credit variants, or Lucene special characters. Before Flagging "missing release", try a ladder: (1) quoted, fielded query; (2) unquoted terms or `dismax=true`; (3) artist-only lookup, then browse that artist's release groups (`release-group?artist=<arid>&limit=100`) and fuzzy-match titles locally. Flag as missing only if the artist exists and none of their release groups match. If the artist is absent, Flag "artist not in MusicBrainz".
- Search runs on a separate index from the database, so very recent edits may take a short while to appear in search even though lookups already show them. The docs don't state the lag; this is an inference. It doesn't matter much here, because missing Releases stay in staging with a Flag and are retried later anyway.
- A 503 must never be read as "not found".

## Open points for downstream tickets

- Default N for the thin-genre Flag and whether artist genres count as a fallback (config).
- How the configured User-Agent contact is provided (config field, default project URL).
- Whether to also use AcoustID/fingerprints or disc IDs for edition matching. That is out of this ticket's scope; MusicBrainz supports `discid` and `isrc` lookups [MB-API].
