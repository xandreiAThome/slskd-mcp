# OpenSubsonic servers as the Library index: support and MusicBrainz IDs

Research for issue #16. Question: which self-hosted music servers can act as slskd-mcp's **Library** index through the OpenSubsonic API, and how reliably do they expose MusicBrainz IDs (MBIDs)?

All sources checked on **2026-12-01**. Source code was read at each repo's default branch on that date unless a version is named. Star counts and release dates come from the GitHub (or GitLab) API on that date.

Sources:

- [SPEC] OpenSubsonic spec repo, https://github.com/opensubsonic/opensubsonic.github.io. Participant list in `content/en/docs/_index.md`; `AlbumID3`/`Child` in `content/en/docs/Responses/`; `search3` in `content/en/docs/Endpoints/search3.md`.
- [ND] Navidrome, https://github.com/navidrome/navidrome
- [GO] gonic, https://github.com/sentriz/gonic
- [LMS] LMS, https://github.com/epoupon/lms
- [AMP] Ampache, https://github.com/ampache/ampache
- [NCM] Nextcloud Music, https://github.com/nc-music/music (the ownCloud edition lives on as https://github.com/nc-music/oc-music, formerly `owncloud/music`)
- [FW] Funkwhale, https://dev.funkwhale.audio/funkwhale/funkwhale
- [SUPY] Supysonic, https://github.com/spl0k/supysonic
- [AIR] Airsonic-Advanced, https://github.com/airsonic-advanced/airsonic-advanced and its maintained fork https://github.com/kagemomiji/airsonic-advanced
- [JF] Jellyfin, https://github.com/jellyfin/jellyfin; plugins https://github.com/lyarenei/JellySonic, https://github.com/johagan94/jellyfin-subsonic

## TL;DR

| Server | OpenSubsonic | `AlbumID3.musicBrainzId` | `Child.musicBrainzId` | `search3` by MBID | Real `path` | Maintained / stars |
|---|---|---|---|---|---|---|
| **Navidrome** | Yes, since v0.50.0 (2023-11-16) | Release ID (v0.50.1+) | **Recording** ID | **Yes, since v0.57.0 (2025-07-01)**: Release, Release group, recording, release-track, artist | **No by default** (synthetic); real absolute path only if the player has "Report Real Path" on | Yes; v0.65.0 2026-11-29; ~25.1k stars |
| **gonic** | Yes, since v0.16.0 (2023-10-09) | Release ID, **only since v0.23.0 (2026-10-22)** | **Recording** ID (v0.16.3+) | **Yes, since v0.17.0 (2025-08-21)**: Release and recording only (no Release group, no artist) | Yes, relative to the music folder | Yes; v0.23.0 2026-10-22; ~2.7k stars |
| **LMS** | Yes, since v3.41.0 (2023-10-11) | Release ID | **Recording** ID (documented) | **Partly, since v3.76.0 (2026-03-15)**: Release and artist only (no Release group, no recording) | Yes, relative to the media library root | Yes; v3.83.0 2026-11-29; ~1.7k stars |
| **Ampache** | Yes, extensions since 7.0.0 (2024-10-23); full OpenSubsonic classes opt-in from 7.6.0, default from 8.0.0 (2026-08-11) | Release ID (tag `mb_albumid`) | **Recording** ID (tag `musicbrainz_trackid` / UFID) | **No** (title rule only) | Yes, absolute server path | Yes; 8.4.0 2026-11-06; ~3.8k stars |
| **Nextcloud Music** | Yes, `openSubsonic: true` since 1.10.0 (2024-01-27), `getOpenSubsonicExtensions` since 1.11.0 | Release ID from tags, **since 3.2.0 (2026-08-30)** | **Recording** ID, since 3.2.0 | **No** in `search3` (name only; MBID search is in its Ampache "advanced search") | Nextcloud-virtual path (user-folder relative), not a host path | Yes; v3.3.1 2026-11-08; 64 stars (new repo) + 633 (ownCloud edition) |
| **Funkwhale** | Yes, since 2.0.0 (2026-03-20); only extension: `formPost` | Release ID (tag `musicbrainz_albumid`) | **Recording** ID (tag `musicbrainz_trackid` / UFID) | **No** (name/title only) | **No**, synthetic `artist/album/NN - title.ext` | Yes; 2.0.13 2026-11-01; 12 stars on GitLab |
| **Supysonic** | **No** (listed on the spec site, but no `openSubsonic` flag found in code) | No | No | No | Yes, relative to the root folder | Yes; 0.8.0 2026-11-09; ~290 stars |
| **Airsonic-Advanced** | **No** | No (MBID only in `getAlbumInfo`, from Last.fm) | No | No | Yes (upstream; fork unverified) | Upstream stale (last release v10.6.0 2020, ~1.4k stars). Fork kagemomiji: last release 11.1.4 2024-09-19, last commit 2026-07; ~270 stars |
| **Jellyfin** (core) | No Subsonic API at all | – | – | – | – | – |
| **Jellyfin plugins** | JellySonic archived (2022); `johagan94/jellyfin-subsonic` is a 0-star scaffold with only `ping`/`getLicense` | – | – | – | – | Not usable |
| **Plex** | No Subsonic API (unverified negative: no first-party source says so either way) | – | – | – | – | – |

Bottom line:

- **Every maintained server that matters except Supysonic speaks OpenSubsonic today**, and all of them fill `AlbumID3.musicBrainzId` with the **Release** ID and `Child.musicBrainzId` with the **recording** ID. None uses the release-track ID for `Child.musicBrainzId`.
- **MBID lookup through `search3` is the weak spot.** Only Navidrome (>= 0.57.0) covers Release, Release group and recording. gonic (>= 0.17.0) covers Release and recording. LMS (>= 3.76.0) covers Release only (plus artist). Ampache, Nextcloud Music and Funkwhale do not match MBIDs in `search3` at all.
- **`path` is not a reliable way to locate files.** Navidrome hides the real path by default, Funkwhale always fakes it, Nextcloud Music gives a Nextcloud-internal path, and the others give a path relative to a root we would have to learn separately.
- **Jellyfin and Plex users are shut out** by an OpenSubsonic requirement. (Side note: Navidrome itself added an experimental *Jellyfin* API in v0.64.0, 2026-09-12, the reverse direction.)

## 1. What the spec says

From [SPEC]:

- `AlbumID3.musicBrainzId` (OpenSubsonic addition): "The album MusicBrainzID". The spec does not say Release vs Release group; every server below uses the Release ID.
- `Child.musicBrainzId` (OpenSubsonic addition): "The track MusicBrainzID". Again ambiguous between recording and release-track. `Child.mediaType` must be sent with `musicBrainzId` "to ensure clients knows what the ID refers to" (song/album/artist), but nothing says which *kind* of song ID.
- `Child.path` is a plain Subsonic field: "The full path of the media". Not OpenSubsonic-specific, and the example is a relative path.
- `search3`: the spec only requires that an **empty query** returns everything (for offline sync). It says nothing about MBID queries, so MBID matching is a per-server extra, not part of OpenSubsonic.
- The spec's participant list (servers): Ampache, Astiga (hosted, commercial), EdgeSonic, funoteka, GainDrive, gonic, LMS, Navidrome, Nextcloud Music, Qm-Music, Radiccio Server, Supysonic. Navidrome, gonic, LMS, Ampache and Nextcloud Music link their own OpenSubsonic docs.

## 2. Per server

### Navidrome [ND]

- **OpenSubsonic**: "Add initial support for OpenSubsonic (#2302)" shipped in **v0.50.0** (release notes, 2023-11-16). `musicBrainzId`, genres, bpm, comment fields followed in v0.50.1 (commit `77735228`); a `getOpenSubsonicExtensions` fix in v0.51.0 (`f543e7ac`, 2024-01-21).
- **MBIDs** (`server/subsonic/helpers.go`): `child.MusicBrainzId = mf.MbzRecordingID` (recording), album `MusicBrainzId = al.MbzAlbumID` (Release), artist `MbzArtistID`, work `MbzWorkID`.
- **MBID search**: `persistence/mediafile_repository.go` uses `fullTextFilter("media_file", "mbz_recording_id", "mbz_release_track_id")`; `persistence/album_repository.go` uses `fullTextFilter("album", "mbz_album_id", "mbz_release_group_id")`. Added in commit `bfa5b299` "feat: MBID search functionality for albums, artists and songs (#4286)", first tag **v0.57.0** (2025-07-01; release notes: "MBID Search: Added functionality to search for albums, artists, and songs by their MusicBrainz ID"). MBIDs are lower-cased before matching. The e2e tests in `server/subsonic/e2e/subsonic_searching_test.go` check that `search3` finds a song by recording ID and by release-track ID, an album by Release ID and by Release group ID, an artist by artist ID, and that an artist MBID returns no songs.
- **Path**: `helpers.go` returns `mf.AbsolutePath()` only when the calling player has `ReportRealPath` set; otherwise `fakePath(mf)` builds `AlbumArtist/Album/NN - Title.ext`. "Report Real Path" is a per-player setting in the Navidrome UI, so slskd-mcp would have to ask the user to switch it on for its client name.
- **Activity**: v0.65.0 on 2026-11-29; ~25.1k stars. Also adds an experimental Jellyfin API in v0.64.0 (commit `fe6ac2e577`, PR #5730).

### gonic [GO]

- **OpenSubsonic**: `getOpenSubsonicExtensions` and the `openSubsonic` key in commit `2caee44`, first tag **v0.16.0** (2023-10-09). Wiki: https://github.com/sentriz/gonic/wiki/subsonic-api-compatibility.
- **MBIDs** (`scanner/scanner.go`): `album.TagBrainzID = MusicBrainzReleaseID`, `track.TagBrainzID = MusicBrainzRecordingID`. Track `musicBrainzId` exposed since v0.16.3 (2024-03-09, commit `f98b232`). Album `musicBrainzId` on `AlbumID3` only since **v0.23.0** (2026-10-22, commit `08607e2` "add musicBrainzId to album responses").
- **MBID search** (`server/ctrlsubsonic/handlers_by_tags.go`, `ServeSearchThree`): if the query is a valid UUID, albums match `albums.tag_brainz_id = ?` (Release ID), tracks match `tracks.tag_brainz_id = ?` (recording ID), artists return nothing (`Where(0)`). No Release group match. Added in PR #579 (`2d4111d`, `7b19101`), first tag **v0.17.0** (2025-08-21).
- **Path** (`spec/construct_by_tags.go`): `filepath.Join(album.LeftPath, album.RightPath, t.Filename)`, i.e. the real path relative to the music folder.
- **Activity**: v0.23.0 on 2026-10-22, commits on 2026-12-01; ~2.7k stars.

### LMS (Lightweight Music Server) [LMS]

- **OpenSubsonic**: `responseNode.setAttribute("openSubsonic", true)` added in commit `621e1f98`, first tag **v3.41.0** (2023-10-11). `SUBSONIC.md` lists supported extensions (apiKeyAuth, formPost, songLyrics, transcoding, etc.).
- **MBIDs**: `Album.cpp` writes `release.getMBID()` (Release ID); `Song.cpp` writes `track.getRecordingMBID()`. `SUBSONIC.md` says: "`musicBrainzId`: note this is actually the recording MBID when this response refers to a song". Both present since v3.41.0.
- **MBID search** (`src/libs/subsonic/impl/endpoints/Searching.cpp`): if the query is a single keyword that parses as a UUID, it looks up `Artist::find(mbid)` and `Release::find(mbid)`; songs are not looked up by MBID. Added in commit `52d31dbe` "Subsonic API: can now search albums and artists using mbid, fixes #826", first tag **v3.76.0** (2026-03-15). No Release group or recording match.
- **Path** (`responses/Song.cpp`): `std::filesystem::relative(track.getAbsoluteFilePath(), library->getPath())`, i.e. real path relative to the media library root.
- **Activity**: v3.83.0 on 2026-11-29; ~1.7k stars.

### Ampache [AMP]

- **OpenSubsonic** (`docs/CHANGELOG.md`): 7.0.0 (2024-10-23) "Add openSubsonic extensions"; 7.6.0 (2025-07-01) added the `subsonic_legacy` preference ("Turn off to enable the new OpenSubsonic classes"); **8.0.0** (2026-08-11) "OpenSubsonic is now used by default". 8.0.0 and 8.5.0 notes say the implementation was audited against the spec.
- **MBIDs** (`src/Module/Api/OpenSubsonic_Json_Data.php`): album `musicBrainzId => $album->mbid`; song `musicBrainzId => $song->mbid`. In `src/Module/Util/VaInfo.php`, `mb_trackid` is read from `musicbrainz_trackid` or the ID3 UFID, which is where Picard writes the **recording** ID; `mb_albumid` is the Release ID.
- **MBID search** (`src/Module/Api/OpenSubsonic/Handler/SearchHandler.php`): `search3` builds `title` rules only for artists, albums and songs. No MBID matching.
- **Path**: `$json['path'] = $song->file` (the absolute file path on the server).
- **Activity**: 8.4.0 on 2026-11-06 (changelog already has 8.5.0 in progress); ~3.8k stars.

### Nextcloud Music [NCM]

- **OpenSubsonic** (`CHANGELOG.md`): 1.10.0 (2024-01-27) added `openSubsonic`, `type`, `serverVersion` to all responses; 1.11.0 (2024-04-21) added `getOpenSubsonicExtensions`; more extensions in 2.0.0, 2.1.0, 2.5.0.
- **MBIDs**: only since **3.2.0** (2026-08-30): "MusicBrainz IDs (Recording Id, Release Track Id, Release Id, Release Group Id, Artist Id, Release Artist Id) from file metadata are stored to DB" and "Song/album/artist responses in the Subsonic API contain the `musicBrainzId` property". `lib/Db/Track.php` stores `mbid` ("MusicBrainz Recording Id") and `mbidRelTrack` separately and sends `musicBrainzId => getMbid()`, the **recording** ID. Album: `$album->getMbid()` (Release ID).
- **MBID search**: `SubsonicController::doSearch` calls `findAllByName`/`findAllByNameRecursive` only. The 3.2.0 note "Advanced search can find tracks/albums/artists by the MBID values" refers to the Ampache-API advanced search, not Subsonic `search3`.
- **Path**: `Track::getPath()` is `folderPath + '/' + filename`, the path inside the user's Nextcloud files, not a host filesystem path.
- **Activity**: the Nextcloud edition moved to `nc-music/music` (created 2025-12-30, v3.3.1 on 2026-11-08, 64 stars); the ownCloud edition `nc-music/oc-music` (formerly `owncloud/music`, 633 stars) is on v2.6.2. The 3.2.0 MBID work is in the Nextcloud edition; whether it was back-ported to oc-music 2.6.x is unverified.

### Funkwhale [FW]

- **OpenSubsonic**: `CHANGELOG.md` 2.0.0 (2026-03-20): "Extend Subsonic API with OpenSubsonic support (#2270)". `api/funkwhale_api/subsonic/renderers.py` sends `openSubsonic: True`; `views.py` exposes `getOpenSubsonicExtensions` with only `formPost`.
- **MBIDs** (`api/funkwhale_api/subsonic/serializers.py`): track `musicBrainzId = track.mbid`, album `album.mbid`. `api/funkwhale_api/music/metadata.py` fills track `mbid` from `musicbrainz_trackid` / `MusicBrainz Track Id` / UFID (`get_mp3_recording_id`), i.e. **recording** ID; album from `musicbrainz_albumid` (Release).
- **MBID search**: `search3` in `views.py` searches `name`/`title` fields only.
- **Path**: `get_track_path()` builds a synthetic `artist/album/position - title.ext`. Funkwhale stores uploads, not a user's folder tree.
- **Activity**: 2.0.13 on 2026-11-01; 12 stars on GitLab (no GitHub repo). Funkwhale is a federated platform; usage as a personal library server is small.

### Supysonic [SUPY]

- **OpenSubsonic**: listed as a participant on [SPEC], but searching `supysonic/api/*.py` and `supysonic/db/*.py` on master found no `openSubsonic` flag, `serverVersion` or extensions endpoint, and the 0.8.0 release notes (2026-11-09) do not mention OpenSubsonic. Treat as **not supported** (unverified whether a branch has it).
- **MBIDs**: none found in the API or models.
- **Search**: `search.py` uses `contains` on names/titles.
- **Path**: `db/models.py` serializes `path` relative to the root folder.
- **Activity**: 0.8.0 on 2026-11-09 (previous 0.7.9 in 2024-12); ~290 stars.

### Airsonic-Advanced [AIR]

- **OpenSubsonic**: no `openSubsonic` in `SubsonicRESTController.java` in either upstream or the kagemomiji fork.
- **MBIDs**: `setMusicBrainzId` appears only in `getArtistInfo` / `getAlbumInfo`, fed from Last.fm (`ArtistBio`, `AlbumNotes`). Not on `AlbumID3` or `Child`.
- **Path**: upstream sets `child.setPath(mediaFile.getPath())`. Not found in the fork's controller by the same grep (moved or removed; unverified).
- **Activity**: upstream `airsonic-advanced/airsonic-advanced` last pushed 2024-04, last GitHub release v10.6.0 (2020); ~1.4k stars. The `kagemomiji/airsonic-advanced` fork's last release is 11.1.4 (2024-09-19) and recent commits are dependency bumps (last 2026-07-08); ~270 stars. Original `airsonic/airsonic` is archived.

### Jellyfin and Plex

- **Jellyfin core** [JF]: code search for "subsonic" in `jellyfin/jellyfin` returns 0 hits; the "Subsonic Client Support" issue (#1308) is closed. No Subsonic API.
- **Jellyfin plugins**: `lyarenei/JellySonic` ("An experimental subsonic plugin") is archived, last push 2022-12-09, 6 stars. `johagan94/jellyfin-subsonic` (created 2026-05-29, 0 stars, no releases) describes itself as an "Early scaffold (0.1.0)" with only `ping` / `getLicense`. Neither is usable as a Library index.
- **Plex**: no Subsonic-compatible API that we know of. Unverified (we found no first-party Plex source either way).

### Other servers on the spec list

Not checked in depth. GitHub stats on 2026-12-01: Qm-Music (`chenqimiao/qm-music`) ~590 stars, last push 2026-09; EdgeSonic (Cloudflare Workers) 6 stars; funoteka 0 stars; Melodee (`melodee-project/melodee-net`) 64 stars. Astiga, GainDrive and Radiccio Server are hosted or closed-source. Their MBID behaviour is **unverified**.

## 3. Reach (rough usage)

GitHub stars are the only consistent proxy we have (no install counts are published for most servers):

| Server | Stars | Speaks OpenSubsonic |
|---|---|---|
| Navidrome | ~25,100 | Yes |
| Ampache | ~3,850 | Yes (default since 8.0.0) |
| gonic | ~2,670 | Yes |
| LMS | ~1,700 | Yes |
| Airsonic-Advanced (upstream + fork) | ~1,400 + ~270 | No |
| Nextcloud/ownCloud Music | ~630 + 64 | Yes |
| Qm-Music | ~590 | Listed on spec site (unverified) |
| Supysonic | ~290 | No |
| Funkwhale | 12 (GitLab) | Yes (2.0.0+) |

Among Subsonic-API servers, the OpenSubsonic ones hold roughly 94% of these stars, and Navidrome alone about 70%. Jellyfin (tens of thousands of stars) and Plex are outside the Subsonic world entirely, so they are excluded whether or not we require OpenSubsonic; what shuts them out is choosing the Subsonic API at all.

## 4. What this means for slskd-mcp

- "Has this Release?" by Release ID: reliable on Navidrome >= 0.57.0, gonic >= 0.17.0 (and needs >= 0.23.0 to read the ID back on `AlbumID3`), LMS >= 3.76.0. On Ampache, Nextcloud Music and Funkwhale we would need to page through albums (e.g. `getAlbumList2` or the spec-mandated empty-query `search3`) and compare `musicBrainzId` ourselves.
- "Has this recording?": `search3` by recording ID works on Navidrome and gonic only. Elsewhere, compare `Child.musicBrainzId` after listing.
- Release group matching through `search3` is Navidrome-only.
- Do not rely on `path` to find files on disk without per-server configuration (Navidrome's Report Real Path, plus knowing the library root for gonic/LMS/Supysonic).
- Version gates matter: an "OpenSubsonic: true" server can still lack album MBIDs (gonic < 0.23.0, Nextcloud Music < 3.2.0) or MBID search. Detect features from `serverVersion` / `type` in the response envelope, not from `openSubsonic` alone.
