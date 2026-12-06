# Config

From [Config shape and loading](https://github.com/xandreiAThome/slskd-mcp/issues/13), with amendments from [Detecting duplicates in the Library and staging](https://github.com/xandreiAThome/slskd-mcp/issues/15), [Handling failed and stalled Downloads](https://github.com/xandreiAThome/slskd-mcp/issues/14) and [MCP tool surface](https://github.com/xandreiAThome/slskd-mcp/issues/12).

## Format and location

- **TOML**, read with `tomllib`. Paths are single-quoted literal strings, so Windows UNC paths (`'\\nas\music'`) need no escaping.
- Default locations from `platformdirs`:

  | OS | Config | Data folder |
  |---|---|---|
  | Linux | `~/.config/slskd-mcp/config.toml` | `~/.local/share/slskd-mcp/` |
  | macOS | `~/Library/Application Support/slskd-mcp/config.toml` | same folder |
  | Windows | `%APPDATA%\slskd-mcp\config.toml` | `%LOCALAPPDATA%\slskd-mcp\` |

- Another config: `--config <path>` or `SLSKD_MCP_CONFIG`; the flag wins. Another data folder: the `data_dir` key.
- The data folder holds `state.db` and the generated beets config (`beets.yaml`). It must be on the MCP host, never in Staging or the Ready folder.
- **The server never writes the config file.** Only `slskd-mcp setup` writes it.

## Keys

```toml
data_dir = '…'                       # optional
auto_download = false

[slskd]
url = 'http://slskd.lan:5030'
api_key = '…'                        # or SLSKD_API_KEY

[paths]
slskd_downloads = '/music/unsorted'  # slskd's downloads dir, as seen from the MCP host
staging_subdir = 'slskd-mcp'         # Staging = slskd_downloads/staging_subdir
ready = '/music/unsorted/ready'      # optional; defaults to <slskd_downloads>/ready

[opensubsonic]                       # required
url = 'http://navidrome.lan:4533'
user = '…'
password = '…'                       # or token; overridable from env

[musicbrainz]
contact = ''                         # optional, added to the User-Agent
thin_genre_max = 1                   # raise thin-genre Flag when at most this many genres are voted
preferred_countries = ['XW']         # preferred Release countries in priority order; [] disables

[discogs]
token = ''                           # optional, or DISCOGS_TOKEN

[download]
quality = ['flac', 'flac-24', 'mp3-320', 'mp3-v0']
duration_tolerance = 5               # seconds
shortlist_size = 5
stall_after = '30m'
queue_stall_after = '6h'
retry_failed_files = 1
max_fallbacks = 3

[beets]                              # passthrough, merged last
```

- Durations are strings like `'30m'` and `'6h'`.
- The OpenSubsonic secret's env var name follows the same pattern as the others (`OPENSUBSONIC_PASSWORD` / `OPENSUBSONIC_TOKEN`).
- `[opensubsonic]` needs a `password` (with its `user`) or a `token`. The password is sent as a salted token, or hex-encoded when the server refuses tokens (Subsonic error 41). `token` is an OpenSubsonic API key (the `apiKeyAuthentication` extension), sent without `user`; a Subsonic `t` token can't be stored, because it changes with each salt.

## Secrets

- `slskd.api_key`, `discogs.token` and the OpenSubsonic password or token come from config **or** env; env wins.
- Tools never echo a secret, only "set / not set".
- When setup writes the config, the file mode is `0600`.

## Paths

- `paths.slskd_downloads` is slskd's downloads directory **as seen from the MCP host**. No slskd-side path is ever configured.
- The Staging folder is `slskd_downloads/staging_subdir`. Each Download is queued with `destination = "<staging_subdir>/<release folder>"`, which slskd resolves relative to its own downloads directory.
- `paths.ready` (default `<slskd_downloads>/ready`) and the Staging folder (`slskd_downloads/staging_subdir`) **must not overlap**: neither may be inside the other. Tagging copies into the Ready folder, then deletes from Staging, so the two may sit on different filesystems; the Ready folder needs room for a whole Release before its Staging copy is deleted and that space freed.

## beets passthrough

- The private beets config is generated into the data folder on every load; see [`filing.md`](filing.md).
- `[beets]` is merged last, for keys such as `fetchart.sources`, `embedart.maxwidth`, `replace`, `asciify_paths` and `art_filename`.
- **Denylist** (validation error), all owned by the generated config:
  - top level: `library`, `directory`, `statefile`, `paths` (use `layout = 'custom'`), `plugins`, `pluginpath`, `per_disc_numbering`, `threaded`, `create_backup_before_migrations` (upgrade backups are ours), and `match` (it moves the weak-match threshold);
  - `import.`: `move`, `copy`, `link`, `hardlink`, `reflink`, `delete`, `write`, `quiet`, `quiet_fallback`, `none_rec_action`, `default_action`, `timid`, `autotag`, `search_ids`, `singletons`, `group_albums`, `set_fields`, `duplicate_action`, `duplicate_keys`, `resume`, `incremental`, `pretend`, `from_scratch`, `flat`;
  - anything genre-related (any key containing `genre`), at any depth.

## Loading and validation

- **The server always starts.** With a missing or invalid config, every tool except `check_setup` returns the shared config-error shape (file, key, problem) plus a pointer to `slskd-mcp setup`.
- **Unknown keys are errors**, with a "did you mean" suggestion. Keys inside `[beets]` are exempt; only the denylist applies.
- **Retired keys:** a key that a release renamed or removed stays in a table of retired keys, and the unknown-key error names what replaced it ("`x` was renamed to `y` in 0.4; update your config"). The old key is never accepted as an alias, the config is never rewritten, and entries are never pruned. See [`releases.md`](releases.md).
- **Hot reload:** at the start of each tool call, if the file's mtime changed, reload it. An invalid edit is reported; never fall back silently to the last good config.

## MusicBrainz User-Agent

`slskd-mcp/<version> ( <project URL> )`, with `musicbrainz.contact` appended when set.

## `slskd-mcp setup`

An interactive, terse CLI for a technical user. Bare `slskd-mcp` is the stdio server; when stdin is a TTY it prints a one-line hint pointing to `setup`.

**Quick path**, each step checked live:

1. slskd URL and key. A failure prints one line (`401: key not accepted`, `403: needs ReadWrite`) with a link to slskd's docs, then asks again.
2. Downloads path, pre-filled from slskd's reported downloads directory when that path exists on this host, then confirmed with the probe file (see [`health-check.md`](health-check.md)).
3. `staging_subdir`.
4. Ready folder (`paths.ready`, optional; defaults to `<slskd_downloads>/ready`, overlap with Staging enforced).
5. OpenSubsonic URL and credentials, checked live.
6. Downloads:
   - Quality preset; the config stores the raw list:
     - Best available: `[flac-24, flac, mp3-320, mp3-v0]`
     - **CD-quality lossless first (default):** `[flac, flac-24, mp3-320, mp3-v0]`
     - Lossless only: `[flac, flac-24]`
     - Space-saving: `[mp3-320, mp3-v0, aac-256]`
   - `auto_download` (default `false`: confirm-first).
7. Clients to install into.

Then a **summary** and "Change anything?", which opens the advanced steps: Discogs token, MusicBrainz contact, and passing secrets by env instead.

- **Re-runnable as an editor:** current values are the defaults; `tomlkit` keeps comments and keys it didn't ask about.
- **`setup --template [path]`** writes the full commented template and no prompts or checks.

**Client registration:**

- Detects Claude Code, Claude Desktop, VS Code, Cursor, Windsurf, Codex, Antigravity (`agy`) and opencode.
- Shows the exact change and asks before writing.
- Uses the client's own CLI where one exists (`claude mcp add`, `code --add-mcp`, `codex mcp add`, `agy mcp add`). Otherwise merges into the client's JSON/JSONC file (opencode's `mcp` key, keeping comments) after writing a `.bak`; if that fails, prints the snippet.
- Updates our existing entry rather than adding a second one.
- The registered command mirrors how setup was launched (`uvx slskd-mcp`, or the absolute path of a `uv tool` / `pipx` install), plus `--config` only when it isn't the default.
- Secrets stay in our config, never in a client's `env` block.
