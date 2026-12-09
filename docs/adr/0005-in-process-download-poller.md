# In-process background poller for automatic fallback and filing

slskd-mcp runs an in-process async background poller inside the MCP server's lifespan to automatically retry, fall back, and file active Downloads without requiring the AI client to repeatedly call `check_downloads`.

## Considered Options

- **Client-driven polling only (`check_downloads`):** the original v1 design had no background work after a tool call returned. In practice, users queue Releases (often with `auto_download`) and expect failed transfers to fall back and completed transfers to be tagged and filed into the Ready folder without having to prompt the AI client to check status every few minutes.
- **Separate daemon or OS service:** survives after the MCP client closes, but violates the zero-setup `uvx slskd-mcp` stdio deployment model and requires service-manager installation, logging, and lifecycle management.
- **In-process background poller tied to the MCP server lifespan:** runs as an `asyncio` task inside the server's lifespan, sleeps on an `asyncio.Event` (0% CPU, 0 HTTP requests) whenever `state.db` has no active Downloads, wakes on server startup (if active Downloads exist) or whenever a Download is queued, and terminates cleanly when the MCP client closes.

## Consequences

- **Zero idle cost:** when no active Downloads exist in `state.db`, the poller blocks on an `asyncio.Event` and makes no HTTP requests.
- **Adaptive cadence:** polls every 5 seconds for the first 30 seconds after queueing, then backs off to 20 seconds while transfers are running or queued. (Originally 30 seconds; shortened to 20 so progress and filing show up sooner.)
- **Shared state machine:** reuses the exact same retry, fallback, and filing logic as `check_downloads`. `stalled` Downloads are still never acted on automatically.
- **Persisted `auto_download`:** `auto_download` is stored on `Download` records in `state.db`, so per-call `request_release(auto_download=true)` gets the same automatic fallback behavior as `config.auto_download = true`.
- **Shortlist reuse:** remaining ranked Candidates from the initial Soulseek search are kept in memory and tried in order on fallback while fresh, falling back to a fresh Soulseek search only when exhausted, stale, or after a server restart.
- **Concurrency and visibility:** a per-Download `asyncio.Lock` serializes the poller, `check_downloads`, and `manage_download`. Background outcomes (`replaces`, `filed`, `flagged`, `unavailable`, `duplicate`) are buffered in memory and reported once on the next `check_downloads` call.
- **No out-of-session daemon:** if the MCP client closes while a Download is still running, polling pauses until the next session starts (when `state.db` is read and polling resumes automatically).
