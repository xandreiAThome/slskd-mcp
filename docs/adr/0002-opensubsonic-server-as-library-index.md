# An OpenSubsonic server is required, and is the Library index

slskd-mcp keeps no index of the Library. To check whether a wanted Release is already filed, it asks the user's OpenSubsonic music server (Navidrome, gonic, LMS, Ampache…), which already indexes the Library, keeps that index fresh, and scans next to the storage instead of over NFS/SMB. Staging and Downloads in progress are checked against slskd-mcp's own records. Decided in [Detecting duplicates in the Library and staging](https://github.com/xandreiAThome/slskd-mcp/issues/15), backed by [OpenSubsonic support and MusicBrainz IDs across music servers](https://github.com/xandreiAThome/slskd-mcp/issues/16).

## Considered Options

- **Adopting the existing Library into the private beets DB** (an in-place import with no autotag, plus explicit rescans): this works with any storage and any player. But it needs a scan CLI and a background rescan tool, the first scan reads every file over the network, and the index goes stale between rescans.
- **Path check** (render the Layout and look for the folder): this misses a hand-made Library, a `custom` Layout, and anything filed under an older Layout.
- **Tag scan per request:** too slow on a large Library over NFS/SMB.
- **slskd's share index:** it stores only paths and audio attributes, no tags or MusicBrainz IDs, and it only covers folders slskd shares.
- **OpenSubsonic as optional, with the beets DB as the fallback:** this keeps Plex and Jellyfin users, but builds two index paths for v1.

## Consequences

- **Plex and Jellyfin users are left out for v1.** Neither has a usable Subsonic API. Supporting them later means a separate adapter or the beets-DB fallback.
- **Capabilities are probed, not trusted.** The `openSubsonic` flag doesn't guarantee MusicBrainz IDs (gonic before 0.23 and Nextcloud Music before 3.2 send none). The server is probed for album IDs and for MusicBrainz ID lookup through `search3`, which only Navidrome 0.57+ supports fully. Every other server gets text search followed by an ID comparison, relying on albums carrying the Release ID and songs the recording ID.
- **`path` is never relied on.** Servers hide it or make it up, so the Library and the slskd downloads folder must not overlap, and the config enforces that.
- **The server lags behind filing.** A Release that has just been filed may not be indexed yet. slskd-mcp's own Download records cover that gap.
- **An untagged Library degrades, it doesn't fail.** The probe can't tell a server that never sends MusicBrainz IDs from a Library whose files have none. So if none of ~50 sampled albums carry an ID, the health check warns, and duplicate checks fall back to name matching (existing albums show as `possible`). Amended in [MCP tool surface](https://github.com/xandreiAThome/slskd-mcp/issues/12).
