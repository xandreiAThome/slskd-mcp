# Release metadata comes from our own MusicBrainz client, not beets' plugin

When filing, beets needs the Release to match the files against and to write tags from. We don't load beets' `musicbrainz` plugin. Instead, an in-process metadata source hands beets the Release that slskd-mcp already looked up through its own MusicBrainz client, built from `domain.Release`. The search ID (the Release MBID) still pins the import. Decided while building [Tag and file Downloads with embedded beets](https://github.com/xandreiAThome/slskd-mcp/issues/29).

## Considered Options

- **beets' `musicbrainz` plugin:** gives the richest tags for free. But beets would make its own MusicBrainz requests, with its own rate limiter competing with ours for the same 1 req/s budget and User-Agent. Every filing would look the Release up a second time, and the filing tests would need a fake metadata source to stay off the network.

## Consequences

- **One MusicBrainz queue.** All MusicBrainz traffic, including filing's, goes through `clients/musicbrainz.py`, and filing makes no network request for metadata.
- **Tags carry only what `domain.Release` holds.** The Release, Release group and recording MBIDs (what Navidrome needs) are written. Label, catalogue number, artist MBIDs, sort names and albumtype are not, until they are added to `domain.Release` and mapped ([#38](https://github.com/xandreiAThome/slskd-mcp/issues/38)). *Amended 2026-12-02 ([#38](https://github.com/xandreiAThome/slskd-mcp/issues/38)): they are now written, from the same single lookup; [`filing.md`](../spec/filing.md) › Embedded beets lists the tags.*
- **beets' tag mapping is ours to keep up.** A beets upgrade that adds or renames `AlbumInfo` / `TrackInfo` fields needs `_album_info` checked. That review is part of the deliberate beets upgrade from [ADR 0001](0001-python-with-embedded-beets.md).
