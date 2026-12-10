# Code organization

How slskd-mcp's code is laid out, which way dependencies point, and where tests go. Read it before adding a module, moving code, or adding a dependency between packages. The **what** to build is in [`docs/spec/`](spec/README.md); this file is the **where**.

Vocabulary: **module**, **interface**, **seam**, **adapter** and **deep** are used in the `codebase-design` sense. A deep module hides a lot of behaviour behind a small interface, and callers and tests cross the same seam.

## Layout

```
src/slskd_mcp/
  __main__.py          entry point: stdio server, or `setup`
  domain.py            shared value types (Release, Candidate, Download, Flag…)
  errors.py            the error hierarchy
  ids.py               short prefixed IDs (dl-, fl-, un-, c-)

  config/              load, validate, reload TOML
  clients/             one adapter per external HTTP service
    http.py            shared httpx setup, User-Agent, retry/backoff helpers
    slskd.py
    musicbrainz.py
    discogs.py
    subsonic.py
  ranking/             Candidates, quality tiers, completeness, order (pure)
  genres/              source chain, normalisation, thin-genre rule (pure core)
  search/              Search texts for Soulseek: ordered, most specific first (pure)
  duplicates/          Library index and Ready-folder duplicate checks over subsonic + state
  filing/              embedded beets: tag and move into the Ready folder (only beets importer)
  state/               state.db: SQLAlchemy models, Store, Alembic migrations
  flow/                the request, choice, download and pending workflows
  health.py            check_setup
  server.py            MCP app (`MCPServer`): 8 tools, schemas, annotations (thin adapter)
  setup/               the `slskd-mcp setup` CLI and client registration

tests/
  unit/                pure modules: ranking, genres, search, config, setup; flow/_resolve over fakes (see Tests)
  clients/             each client against recorded fixtures
  integration/         filing with real beets, state with real SQLite, flow with fakes
  tools/               the MCP server driven in process
  fakes/               in-memory adapters for the seams, and builders for domain test data
  fixtures/<service>/  recorded JSON responses, one folder per service; `fixtures/load.py` reads them
```

Add a new file inside an existing package before adding a package. A new package needs a row in **Packages** below.

## Commands

The project is managed with **uv**. Run every tool through it, so the locked environment is used:

| Task | Command |
|---|---|
| Install dependencies | `uv sync` |
| Add a dependency | `uv add <pkg>` (`uv add --dev <pkg>` for test and lint tools) |
| Tests | `uv run pytest` (one file: `uv run pytest tests/unit/test_ranking.py`) |
| Types | `uv run pyright` |
| Lint and format | `uv run ruff check --fix` and `uv run ruff format` |
| Dependency direction | `uv run lint-imports` |
| New migration | `uv run alembic revision --autogenerate -m "<what>"` (compares the models with a scratch `dev-state.db`: run `uv run alembic upgrade head` first) |
| Run the server | `uv run slskd-mcp` |

Commit `uv.lock` with every dependency change.

## Packages

Each package presents one small interface from its `__init__.py`. Everything else in the package is private: other packages import only what `__init__.py` exports.

| Package | Interface (sketch) | Hides |
|---|---|---|
| `config` | `load(path, retired=RETIRED) -> Config \| ConfigError`, `default_config_path(flag)`, `ConfigWatcher(path).current()` (reloads when the file changed; a broken edit stays an error until fixed), `RETIRED` / `Retired(since, replacement)` (renamed and removed keys), `CONFIG_TEMPLATE` (the commented template) | TOML parsing, env overrides, validation, "did you mean", the retired-key messages, mtime reload |
| `clients.musicbrainz` | `MusicBrainz.lookup_release` (with the Release's and Release group's genres), `.search_releases(terms, mode)`, `.search_recordings(terms, mode)`, `.search_artists`, `.artist_release_groups`, `.release_group_releases`, `.url_lookup(url) -> UrlLinks` (the Releases and Release groups linked to a Discogs URL), `.artist_genres` | the 1 req/s queue, backoff on a 503 or a failed connection, paging, escaped Lucene queries and the official-album filter, JSON → domain types |
| `clients.slskd` | `Slskd.search(text) -> list[UserResponse]`, `.list_folder`, `.queue_batch`, `.batch_status`, `.cancel`, `.check_access() -> Access`, `.probe_file_visible`, `.downloads_directory() -> str \| None` | start/poll/fetch, state-flag parsing, base64 paths |
| `clients.discogs` | `Discogs.create(token=…, clock=…)`, `.find(terms: SearchTerms) -> DiscogsHit \| None` (a master hit points at its main release; only the hit's `release_id` and `url` are ever saved) | token header, master → release search (`track=` for a Track), unofficial filter, 1 req/s (60/min) |
| `clients.subsonic` | `Subsonic.create(url, user, password, token)`, `.server_info() -> ServerInfo` (`ping` and the OpenSubsonic extensions; reported, never relied on), `.probe() -> IndexCapabilities` (always probes), `.capabilities()` (the last probe's outcome, probing first when there is none or the Library was empty), `.search(query) -> IndexHits` (`search3`: `IndexedRelease`s and `IndexedTrack`s, by text or by MusicBrainz ID), `.album_tracks(album_id) -> tuple[IndexedTrack, ...] \| None` | salted-token auth (hex password when the server refuses tokens, `apiKey` for a token), `f=json`, the response envelope and error codes, `""` IDs as `None`, the probe's sample and ID searches |
| `ranking` | `rank(release_group, release_id, responses, prefs, list_folder) -> Ranking`, `unaccepted_tier(format, bit_depth, accepted) -> QualityTier \| None`, `track_file(candidate, track) -> SharedFile`, `unchecked(release, responses, prefs) -> tuple[Candidate, ...]` (missing-release override: no completeness check) | grouping into Candidates, disc merging, tiers, completeness, edition switch, near-miss |
| `genres` | `decide(sources) -> Decided`, `GenreSources(release_group, release, discogs, artist, suggested)` (`GenreSources.of(release, suggested)`), `is_thin(genres, max_genres)`, `recording_genres_map(release)`, `track_genres(release, track)` | normalisation, vote summing, source order |
| `search` | `search_texts(release, track=None, *, group_title=None) -> list[str]`, `override_search_texts(artist, title) -> list[str]`, `plain(text) -> str` (all pure) | the order of Search texts, de-duplication, the Latin-only part of a mixed-script title, the short form of a long query with its stopwords |
| `duplicates` | `check(index, store, release, group, track=None, *, ready=None) -> list[Duplicate]` (strongest first), `in_library(index, release, group=None, track=None)` (the Library index alone: the repeat at filing), `in_ready(ready, release, group=None, track=None)` (Ready-folder duplicate check), `LibraryIndexPort` (`capabilities`, `search`) | fast / portable / name-only paths, ID and name comparison, Ready-folder scan, one Duplicate per album, `downloading` and `held` from state |
| `filing` | `Filer.create(ready, …)`, `Filer.file(ToFile(release=…, folder=…, genres=…, track=None, track_genres=…)) -> Filed \| WeakMatch` (`Filed` lists `FiledFile`s, `PathCollision`s, and `duration_matched`), `Filer.inspect_staged(folder) -> StagedFolder` (one pass over a staged folder: unanimous embedded `mb_albumid`, audio durations, whether audio remains), `READY_PATH_FORMAT`, `paths_config()`, `target_folder(release)` (the Ready-folder subfolder shown in the Candidate choice), `scan_ready(ready)` (reads embedded tags of files waiting in the Ready folder), `Filer.retag_genre(paths, genres, track_genres=…)` (rewrites only the `genre` tag of files still in the Ready folder) | beets config generation and its process-wide state, ephemeral beets DB per import, `ImportSession` subclass, `Library`/`Album` subclasses that keep existing cover art, the in-process metadata source |
| `state` | `Store.open(db, migrations=MIGRATIONS) -> Store` (migrates; raises `StateTooNew`, or `ConfigError` when it can't be opened), `.close()`, methods per record: `.save_download`, `.download`, `.downloads`, `.downloads_of(release_group_id)`, `.staging_subfolders`, `.staging_subfolder_in_use(staging_subfolder, *, exclude_download_id=None)`, `.record_progress(download_id, bytes, at)` (only the stall baseline, so a concurrent retry isn't overwritten), `.delete_download`; `.raise_flag` (upserts by subject and kind, adding to its `library_paths`), `.save_flag`, `.flag`, `.flags`, `.thin_genre_flag(release_group_id)`, `.delete_flag`, `.clear_blocking_flags`; `.save_unavailable` (upserts by Release and Track, adding its `attempts`: one per failed Candidate), `.unavailables`, `.delete_unavailable`, `.clear_unavailables`; `.pending_counts`; `.save_genre_override`, `.has_genre_override`, `.genre_overrides`, `.delete_genre_override`; `check_openable(db, migrations=MIGRATIONS)` for `check_setup` (read-only, raises the same); `MIGRATIONS`, the Alembic script folder that tests copy to stand in for another build | SQLAlchemy models and sessions, Alembic and the backup before a migration, JSON columns for nested domain types |
| `flow` | `Flow.lookup_release(item) -> LookupOutcome` (`LookupResolved \| LookupAmbiguous \| NotFoundItem \| ItemError`), `Flow.request(items, auto_download=None, allow_duplicate=False)`, `.choose`, `.offer_together(choice_ids)` (the combined table's `confirm_id`), `.check_downloads`, `.run_poller`, `.poll_once`, `.poll_interval_for_active`, `.manage_download(download_id, cancel \| switch \| discard \| file_anyway) -> Cancelled \| NeedsChoice \| UnavailableItem \| Discarded \| DownloadReport`, `.list_pending`, `.manage_pending` (`retry`, `dismiss`, `override_genre`, `remove_override`, `set_elsewhere_url`, `download_override`) | step order, the choice store, retry/fallback/stall rules, clearing rules, the Download tracker (`flow/_tracker.py`, not exported) with its per-Download locks, final-report cache and background buffer |
| `setup` | `run_setup(config_path, *, is_default_config=True, io=None, slskd_factory=None, subsonic_factory=None, register_clients=None) -> int`, `write_template(path) -> None`, `QUALITY_PRESETS`, `ConsoleIO`, `SetupIO`, `SlskdSetupPort`, `SubsonicSetupPort`, `ClientRegistrar`, `CommandResult`, `default_register_clients` | interactive prompts, live service checks and probe file, tomlkit editing preserving comments/keys, mode `0600` atomic write, 8-client detection and CLI/JSONC registration |

The interfaces above are a starting point. Change one when a ticket needs it, keeping it small, and update this table in the same commit.

## Dependency direction

Imports point down this list, never up or sideways across the same level:

1. `__main__`, `server`, `setup`, `health`
2. `flow`
3. `duplicates`
4. `ranking`, `genres`, `search`, `filing`, `state`, `clients.*`, `config`
5. `domain`, `errors`, `ids`

Rules on top of the order:

- `ranking`, `genres` and `search` are **pure**: no I/O, no clock, no config objects. Their dependencies come in as arguments (a `list_folder` callable, a `sources` object, a preferences value).
- Only `filing` imports `beets`. Only `state` imports `sqlalchemy` or `alembic`. Only `clients.*` imports `httpx`. Only `server` imports `mcp`.
- Packages on level 4 don't import each other. When two of them need to cooperate, `flow` (or `duplicates`) calls both.
- `domain` imports only the standard library.

CI enforces the order with `import-linter` contracts in `pyproject.toml`. The "only X imports Y" rules are about direct imports (`allow_indirect_imports`); the layer contract is transitive. Fix a broken contract by moving code, not by editing the contract.

A new package joins the contracts in the same change: add it to the layer contract, and to the `source_modules` of every "only X imports Y" contract except its own. Those contracts list packages by name, so one left out may import anything.

## Seams and adapters

A seam exists only where something actually varies:

| Seam | Real adapter | Test adapter |
|---|---|---|
| Each `clients.*` class | httpx against the service | `tests/fakes/` in-memory fake, plus fixture-backed tests of the real one |
| `filing.Filer` | embedded beets | `tests/fakes/filer.py`, for `flow` tests: scripts `inspect_staged` per folder and follows the files on disk for `has_audio` |
| `health.SlskdHealthPort` | `clients.slskd.Slskd` | `tests/fakes/slskd.py`, for tool tests of `check_setup` |
| `health.SubsonicHealthPort` (and `server.LibraryIndexPort`, which adds `capabilities` for the probe at start), `duplicates.LibraryIndexPort` | `clients.subsonic.Subsonic` | `tests/fakes/subsonic.py`, an in-memory Library index whose probe follows what it holds |
| Clock (`domain.Clock`) | `domain.SystemClock`: `time.monotonic`, UTC now, `asyncio.sleep` | `tests/fakes/clock.py`, a settable clock whose `sleep` advances time, for the MusicBrainz queue, polling, stall thresholds and choice expiry |
| `setup.SetupIO` | `setup.ConsoleIO`: `questionary` widgets on TTY (`ask`, `confirm`, `select`, `checkbox`, `path`) with plain stdin/stdout + `getpass` fallback when non-TTY | `tests/fakes/setup.py` (`FakeSetupIO`), scripted answers/selections and recorded output |
| `setup.SlskdSetupPort`, `setup.SubsonicSetupPort` | `clients.slskd.Slskd`, `clients.subsonic.Subsonic` | `tests/fakes/slskd.py`, `tests/fakes/subsonic.py` |
| `setup.ClientRegistrar` | `setup.default_register_clients`: 8-client detection and CLI/JSONC registration | stub callable in `tests/unit/test_setup.py`; `default_register_clients` tested directly with fake `which`/`run_cmd` in `tests/unit/test_setup_clients.py` |

`state.Store` has one adapter: tests use a real SQLite file in a temporary folder. The filesystem is real too, in temporary folders.

**Wiring:** `server.py` builds a `Services` object (config, clients, store, filer, clock, and the Library index: the same `Subsonic` client `check_setup` uses, so the probe's outcome is shared) and hands `Flow` a function that returns the current one. `Services.discogs` is used only while `config.discogs.token` is set, so without a token Discogs is never called. `Services`, and the Protocols its dependencies satisfy (`SlskdPort`, `MusicBrainzPort`, `FilerPort`, `DiscogsPort`, and `duplicates.LibraryIndexPort`), are defined in `flow` (the last in `duplicates`, which asks it), so the real clients and the fakes both fit without `flow` naming either. `health` defines its own Protocols (`SlskdHealthPort`, `SubsonicHealthPort`) the same way, and `server.py` passes it the slskd and OpenSubsonic clients for the current config. `server.py` keeps one `Subsonic` per connection setting, so the capability probe's outcome lives as long as those settings; the MCP server's lifespan runs the probe in the background at start (`App.probe_library_index`), and only logs what it finds. Nothing creates its own dependencies or reads a module-level global. When the config reloads, `Services` is rebuilt; the in-memory choice store lives on `Flow` and survives the rebuild. Downloads live in `state.db`, so they survive a restart too. `server.py` keeps one `Store` per `state.db` path, and `__main__` opens it before serving (`App.start`), so a pending migration runs at start and a newer `state.db` stops the server before anything writes to the data folder. `App.close` closes the Stores at shutdown.

## Types

- **Domain types** (`domain.py`): frozen dataclasses named with [`GLOSSARY.md`](../GLOSSARY.md) terms: `Release`, `ReleaseGroup`, `Track`, `Candidate`, `Download`, `Flag`, `Unavailable`, and the Library index's `IndexedRelease` and `IndexedTrack` (the server's album and song, named for what they stand for), `IndexHits`, `IndexMode` and `IndexCapabilities`, and the `Duplicate` (with its `DuplicateKind`) the duplicate check finds. Code uses the glossary's word everywhere; its _Avoid_ words (album, result, job, transfer for a whole Release) stay out of names.
- **Wire types:** each client parses JSON into its own private models and returns domain types. Raw service JSON never leaves `clients/`.
- **Tool types:** Pydantic models in `server.py` (or `server/` if it grows) define inputs and `structuredContent` (omitting `outputSchema` from `list_tools()`). `flow` returns domain types; `server` converts them.
- **Config types:** Pydantic models with `extra="forbid"` in `config/`.
- **ORM models** stay inside `state/`. `Store` returns domain types.
- Pyright runs strict on `src/`. Use `Literal` unions or `enum.StrEnum` for states and kinds (`in_progress`, `weak-match`…), with values matching the spec's strings exactly.

## Async

- Tools, `flow` and the clients are `async` (the `mcp` SDK and httpx are async).
- beets is synchronous: `filing` runs it through `anyio.to_thread.run_sync`, and its interface is async.
- `state` is synchronous: local SQLite calls are short and are made directly.
- The MusicBrainz queue is process-wide: one `MusicBrainz` instance per `Services`.

## Errors

- `errors.py` holds one base `SlskdMcpError` and a subclass per case callers handle differently: `ConfigError`, `ServiceUnavailable` (with service name), `AuthRejected`, `NotFound`, `FilingFailed` (beets could not file the Release; the import was undone, with any `leftovers` the undo could not remove).
- "Not found" in a lookup is a return value (`None`, or an empty list) when it's a normal outcome; it's an exception only when the caller can't continue. A MusicBrainz 503 is always `ServiceUnavailable`, never "not found".
- `server.py` is the only place errors become the shared tool error shape, and the only place that removes secrets from messages.

## Tests

- **Test through the interface.** Each package is tested through what its `__init__.py` exports. A test that needs a private function is a sign the interface is the wrong shape.
  - **Exception: a private module that a ticket names as a test seam.** When a ticket asks for table-driven tests of one private module inside a package, because driving every case through the package's interface would repeat the same setup per case, those tests may import that module directly. They test only that module's own functions, over the shared fakes, and live in `tests/unit/`. Today this is `flow/_resolve.py`, tested in `tests/unit/test_resolve.py` with `tests/fakes/musicbrainz.py`. Don't export the module from `__init__.py` to avoid this.
- **Fixtures:** recorded from a real service once, trimmed to what the test needs, with secrets and usernames replaced. Name each file after the case (`release-ok-computer.json`, `batch-partial-failure.json`). A state that can't be recorded yet, such as a failure nobody has seen, may be hand-written from the researched shape; record it when it comes up. While both kinds exist for a service, recordings carry a `recorded-` prefix.
- **Fakes** implement the same interface as the real adapter and are shared from `tests/fakes/`; each test builds its scenario through the fake's setup methods.
- `flow` tests: fake clients, fake filer, fake clock, real `Store`.
- `filing` tests: real beets on small generated audio files in a temporary folder. `tests/fakes/audio.py` copies the silent FLACs in `tests/fixtures/audio/` and tags them; fetchart is limited to the `filesystem` source so no test reaches the network.
- No test reaches the network. A test that needs a live service belongs on the smoke-test checklist instead.

## Adding code

When a ticket needs something new, place it by this order:

1. Pure logic about a domain concept → `ranking`, `genres`, or a new pure package.
2. Talking to an external service → the matching `clients.*` class.
3. Persisting something → a `Store` method plus an Alembic migration.
4. Sequencing steps or deciding what to ask the user → `flow`.
5. MCP shape, schema or wording → `server.py`.

Keep each change's tests in the matching `tests/` folder, and update this file in the same commit when a package, seam or dependency rule changes.
