# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Releases that rename or remove a config key, change what the data folder holds,
or move the beets pin include an Upgrade notes heading.

## [Unreleased]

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

[Unreleased]: https://github.com/xandreiAThome/slskd-mcp/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/xandreiAThome/slskd-mcp/releases/tag/v0.1.0
