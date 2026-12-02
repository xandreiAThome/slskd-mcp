# To verify while building

Facts the spec relies on that were researched from docs or source but not tried against a running system. Each one is copied into the ticket where it matters. If a check fails, raise it before working around it; it may change the spec.

| # | Check | Matters for | How |
|---|---|---|---|
| 1 | **beets pin:** `2.14.*` is still current, and a quiet import with `search_id` plus `quiet_fallback: skip` behaves as researched (a Release with missing tracks is skipped as a weak match) | Tag and file | **Verified on 2.14.1** (2026-12-02): `2.14.1` is current; a Release with a missing Track is capped at a medium recommendation by `match.max_rec.missing_tracks` and skipped |
| 2 | **beets internals:** the `ImportSession` subclass hooks give a structured skip / duplicate outcome; in-process registration of `$top_genre` and the disc prefix works | Tag and file | **Verified on 2.14.1** (2026-12-02): `choose_match` gets the recommendation and candidates; `$top_genre` is an item field set on apply, the disc prefix a plugin template field. Listeners and plugins are process-global and cached (`find_metadata_source_plugins`, `get_metadata_source`, `get_penalty`), so each import resets them |
| 3 | **beets duplicate detection** fires on the MusicBrainz Release ID across two imports | Duplicates | Integration test |
| 4 | **slskd batch endpoint** and `options.destination` exist and behave as researched on the slskd version you run (0.26.x researched) | Skeleton and download | **Verified on 0.26.2** (2026-12-02): a 100-file batch landed in `<staging_subdir>/<release folder>`, disc folders flattened into it. `options.externalId` is accepted but not returned on the batch |
| 5 | **slskd Files API probe:** `GET /api/v0/files/downloads/directories/{base64}` sees a file written on the MCP host through NFS | Health check | **Verified on 0.26.2** (2026-12-02), NFS mount. Subfolders are listed without their files |
| 6 | **Transfer states:** a retried transfer returns to `Queued, Locally`; queue-full `Rejected` reasons are recognisable in the `exception` text | Failures | Fixtures from a real failed transfer |
| 7 | **Cancel endpoint** for a transfer and whether it deletes partial files itself | Failures | Smoke test |
| 8 | **Navidrome `search3`** matches Release and Release group MBIDs on your Navidrome version | Duplicates | Probe against your Navidrome |
| 9 | **Navidrome 0.65.0 and moved files:** whether play counts, ratings, stars and playlists survive a move, and what decides it (tags or MusicBrainz IDs) | README guide | Navidrome docs, then a test move |
| 10 | **Client registration commands** (`claude mcp add`, `code --add-mcp`, `codex mcp add`, `gemini mcp add`) and each client's config file path and shape are current | Setup | Each client's docs |
| 11 | **MusicBrainz 503s** at 1 req/s: the backoff settles without user-visible failures during a 20-item request | Free-text requests | Manual run, not CI |
