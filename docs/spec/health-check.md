# Health check

`check_setup()`, from [Config shape and loading](https://github.com/xandreiAThome/slskd-mcp/issues/13), [Detecting duplicates in the Library and staging](https://github.com/xandreiAThome/slskd-mcp/issues/15) and [MCP tool surface](https://github.com/xandreiAThome/slskd-mcp/issues/12).

Read-only. Works even when the config is missing or invalid, and reports each check as `ok`, `warn` or `fail` with a one-line reason and, where useful, a fix.

The response also reports the running slskd-mcp version ([`releases.md`](releases.md)).

## Data folder

- `state.db` is not at a revision newer than this build knows ([`state.md`](state.md)).
- The learned-mappings file, if present, is not at a newer `version` ([`genres.md`](genres.md)).

## Config

- File found, parses, no unknown keys, no denylisted `[beets]` keys, no overlap between `paths.library` and `paths.slskd_downloads`.
- Secrets: "set / not set" only.

## slskd

- Reachable at `slskd.url`.
- The API key is accepted and has the **ReadWrite** (or Administrator) role.
- **Probe file:** write a small file under the Staging folder on the MCP host, then confirm slskd sees it through its Files API (`GET /api/v0/files/downloads/directories/{base64 subdir}`). This proves `paths.slskd_downloads` maps to slskd's real downloads directory. Delete the probe afterwards.
- slskd's `retention.files.complete` won't delete files from Staging.

## Paths

- `paths.slskd_downloads`, the Staging folder and `paths.library` exist and are writable.
- The data folder exists (create it) and is writable.

## OpenSubsonic

- Reachable, credentials accepted, OpenSubsonic supported.
- The capability probe from [`duplicates.md`](duplicates.md): reports fast path or portable path, and **warns** (not fails) when no sampled album carries a MusicBrainz ID ("Library index can only match by name; existing albums will show as `possible` duplicates").

## Optional

- Discogs: token set or not; if set, one authenticated call succeeds.
- MusicBrainz: one lookup succeeds with our User-Agent.
