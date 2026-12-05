# External API clients

Each is a small `httpx` client in its own module, tested against fixtures. Full research notes are on the throwaway `research/*` branches linked from each ticket.

## slskd

From [slskd HTTP API: search, download, and completion](https://github.com/xandreiAThome/slskd-mcp/issues/2) ([findings](https://github.com/xandreiAThome/slskd-mcp/blob/research/slskd-api/research/slskd-api.md)). Researched against 0.26.x.

- Auth: `X-API-Key` header; the key needs **ReadWrite** or Administrator. Routes are under the unversioned `/api/v0/`.
- **Search:** `POST /searches {searchText, id?, searchTimeout, responseLimit, fileLimit}` → poll `GET /searches/{id}` until `isComplete` → `GET /searches/{id}/responses`. Responses only appear once complete. Each response is per user: `username, hasFreeUploadSlot, queueLength, uploadSpeed, files[{filename, size, extension, bitRate?, bitDepth?, sampleRate?, length?, isVariableBitRate?}], lockedFiles`.
- **Folder listing:** `POST /users/{username}/directory {directory}`.
- **Batch:** `POST /transfers/downloads/batches {id?, searchId?, username, files[{filename,size}], options{destination?, externalId?}}` → 201 / 207 (partial) / 200 (all failed), with `{batch, failures[]}`. `failures[]` only reports **local** enqueue problems; remote failures show up later as `Completed, *` transfers.
- **Status:** `GET /transfers/downloads/batches/{id}` → batch plus `transfers[]` with `state, bytesTransferred, percentComplete, attempts, nextAttemptAt, exception`. States are flag strings (`"Completed, Succeeded"`). No aggregate status.
- **Cancel:** cancel each transfer (`DELETE /transfers/downloads/{username}/{id}`).
- **Files API:** `GET /files/downloads/directories/{base64 subdir}`, for the health-check probe.
- Files land at `<slskd downloads>/<destination>/<remote basename>`; slskd renames on a name clash, so list the folder on the host to get real names. The Transfer API returns no local path.

## MusicBrainz

From [MusicBrainz API: resolving releases, genres, and rate limits](https://github.com/xandreiAThome/slskd-mcp/issues/3) ([findings](https://github.com/xandreiAThome/slskd-mcp/blob/research/musicbrainz-api/research/musicbrainz-api.md)).

- No account for reads. A meaningful User-Agent is required ([`config.md`](config.md)).
- **One serialized queue, 1.1 s between requests**, process-wide (MusicBrainz allows one a second, but live, exactly 1.0 s drew a 503 on over a third of requests). A 503 means slow down: back off and retry (2, 4, 8, 16 s), waiting at least what `Retry-After` asks. A failed connection (refused, reset, timed out) is retried the same way. Never treat a 503 as "not found". When a `request_release` search without `mbid` or `track` still fails with a 503, its error includes a hint telling the client it can search `musicbrainz.org` directly for the Release URL or MBID and retry with `mbid` (or ask the user for the URL if it has no web access).
- `inc=genres` gives `{id, name, disambiguation, count}`, unsorted. Genres sit mostly on the Release group and artist.
- Lookups cap linked lists at 25; browse pages up to 100.
- 404 unknown MBID, 400 malformed MBID, 200 with `count: 0` for an empty search. A search with stray Lucene syntax is **not** a 400: it is a 200 of whatever the misparsed query matched, so search terms are always escaped.
- Search scores are normalised: the best hit scores 100 whatever it is. A search result's Release group has no `first-release-date` (a browse's has); it does have its `disambiguation`. A recording search lists each recording's `disambiguation` ("live, …", "karaoke") and its Releases, each with its own artist credit.
- URL lookup: `url?resource=<url>&inc=release-rels`, to check whether a Discogs release is already in MusicBrainz.

## Discogs (optional)

From [Discogs API: proving a release exists elsewhere](https://github.com/xandreiAThome/slskd-mcp/issues/5) ([findings](https://github.com/xandreiAThome/slskd-mcp/blob/research/discogs-api/research/discogs-api.md)).

- Skipped entirely without `discogs.token`; unauthenticated calls get 401. 60 requests/min with auth, plus a unique User-Agent.
- `GET /database/search?type=master&artist=…&release_title=…`, then `type=release`, or `track=…` for a Track. Drop results whose `format` contains `"Unofficial Release"`.
- Report: canonical release URL (`https://www.discogs.com/release/{id}`), title, year, country, formats, label, catalogue number. A release URL (not a master URL) works with MusicBrainz import tools.
- Terms: show "Data provided by Discogs" with a link next to the data; non-affiliation notice in the README; store only the Discogs ID and URL; never bundle a shared key; no images or marketplace data.

## OpenSubsonic

From [OpenSubsonic support and MusicBrainz IDs across music servers](https://github.com/xandreiAThome/slskd-mcp/issues/16) ([findings](https://github.com/xandreiAThome/slskd-mcp/blob/research/opensubsonic-servers/research/opensubsonic-servers.md)).

- Standard Subsonic auth (token + salt, or password) and `f=json`.
- Endpoints used: `ping`, `getOpenSubsonicExtensions`, `getAlbumList2` (for the probe sample), `search3`, `getAlbum`.
- `search3` by MBID: Navidrome 0.57+ (Release, Release group, recording), gonic 0.17+ (Release, recording), LMS 3.76+ (Release). Others: none.
- No server is trusted on `path`, the `openSubsonic` flag, or version alone.
