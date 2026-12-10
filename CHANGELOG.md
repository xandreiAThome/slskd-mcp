# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Releases that rename or remove a config key, change what the data folder holds,
or move the beets pin include an Upgrade notes heading.

## [Unreleased]

## [0.3.0] - 2026-12-10

### Added

- The missing-release override now tries a short Search text after the full
  text for long requests, stopping at the first query that yields a
  qualifying folder (#105).

### Changed

- The background download poller backs off to every 20 seconds (was 30) after
  the first 30 seconds of a Download, so progress and filing show up sooner.

### Fixed

- A `weak-match`, `filing-failed` or staged `missing-release` Flag retry now
  files by the same rules as a Download: it checks the Library as well as the
  Ready folder for duplicates, tries another edition in the Release group when
  beets can't match, and tags with fresh MusicBrainz genres. A Flag holding a
  Download's staged folder keeps its `allow_duplicate` (#101).
- Missing-release Flag retries by MBID: a staged retry now matches the Track
  by a partial title, and a retry with no staged Download keeps the original
  Track and suggested genres instead of requesting the whole Release. A
  staged retry that finds several Release groups keeps the Flag and lists
  each Release group with its MBID (#106).
- `request_release` returns a not-found result when a Release group was
  found but has no eligible Release, instead of raising a
  `missing-release` Flag or suggesting Discogs; the MusicBrainz 503 hint now
  only accompanies a free-text `missing-release` Flag retry (#106).
- A Download that already adopted an edition from embedded tags no longer
  runs the edition fallback on a later attempt.

## [0.2.0] - 2026-12-06

### Added

- Read-only `lookup_release` MCP tool for stateless MusicBrainz Release
  inspection (#92).
- In-process background download poller that automatically tracks and advances
  active Downloads (#88).
- `preferred_countries` configuration option and English/Latin Release
  prioritization when selecting MusicBrainz Releases.
- Soulseek search fallbacks for Release-group queries, short queries, and
  Latin-only fallback for mixed-script titles, plus multi-disc edition merging
  during ranking.
- Per-track MusicBrainz recording genre tagging when recording genres are
  present (#91).
- Broadened credit tagging for arranger, performer, instrument, vocal, and
  standard role credits (#96).
- `mbid` + `track` support in `request_release` with a MusicBrainz 503 hint
  for Track lookups (#90).
- Thin-genre-cleared note emitted when filing clears an open Flag, plus server
  guidance to surface the MusicBrainz `voting_url` for thin-genre Flags.

### Changed

- Omit `outputSchema` from MCP tool definitions for broader client
  compatibility (#97).
- Improved beets matching for untagged files with relaxed thresholds and
  Release-group edition fallback (#89).

### Fixed

- Clean up Staging folders with leftover files and prune empty ancestor
  directories (#93).
- Ignore partial Releases when checking for full-album duplicates (#86).
- Refresh MusicBrainz genres on filing and clear resolved thin-genre Flags
  (#87).

## [0.1.0] - 2026-12-04

### Added

- MCP server with 7 tools (`request_release`, `choose`, `check_downloads`,
  `manage_download`, `list_pending`, `manage_pending`, `check_setup`) for
  finding, downloading, tagging, and filing Releases and Tracks through slskd.
- Interactive `slskd-mcp setup` wizard with `--template` mode and registration
  for 8 MCP clients.
- Duplicate checks across the OpenSubsonic Library index, active Downloads,
  Staging folder, and Ready folder.
- Embedded beets tagging and filing with MusicBrainz metadata, cover art, and
  genre rules.
- SQLite state store with automatic Alembic migrations and pre-migration
  backups.
- Runtime version reporting in `check_setup` and the MusicBrainz `User-Agent`
  header.
- GitHub Actions release workflow that publishes to PyPI through trusted
  publishing on `v*` tags.

[Unreleased]: https://github.com/xandreiAThome/slskd-mcp/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/xandreiAThome/slskd-mcp/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/xandreiAThome/slskd-mcp/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/xandreiAThome/slskd-mcp/releases/tag/v0.1.0
