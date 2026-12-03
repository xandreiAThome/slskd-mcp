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
- The data folder holds `state.db`, `beets.db` (with its `beets.version` marker and upgrade backup), the generated beets config (`beets.yaml`) and the learned genre mappings. It must be on the MCP host, never in the Library.
- **The server writes the config in one case only:** `preview_layout` with `apply: true` writes `layout` (and `[layout_custom]`) through `tomlkit`, keeping comments. `slskd-mcp setup` is the other writer. Nothing else touches the file.

## Keys

```toml
data_dir = '…'                       # optional
layout = 'genre-artist-album-year'   # preset name, or 'custom'
auto_download = false

[slskd]
url = 'http://slskd.lan:5030'
api_key = '…'                        # or SLSKD_API_KEY

[paths]
slskd_downloads = '/music/unsorted'  # slskd's downloads dir, as seen from the MCP host
library = '/music/library'
staging_subdir = 'slskd-mcp'         # Staging = slskd_downloads/staging_subdir

[opensubsonic]                       # required
url = 'http://navidrome.lan:4533'
user = '…'
password = '…'                       # or token; overridable from env

[musicbrainz]
contact = ''                         # optional, added to the User-Agent
thin_genre_votes = 2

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

[layout_custom]
format = '…'                         # raw beets path format, only when layout = 'custom'

[genres]                             # Top-level genre → MusicBrainz genres; replaces the shipped default
Electronic = ['techno', 'house', 'ambient', 'idm']

[beets]                              # passthrough, merged last
```

- Durations are strings like `'30m'` and `'6h'`.
- If `[genres]` is present it **replaces** the shipped default table; it does not merge.
- The OpenSubsonic secret's env var name follows the same pattern as the others (`OPENSUBSONIC_PASSWORD` / `OPENSUBSONIC_TOKEN`).
- `[opensubsonic]` needs a `password` (with its `user`) or a `token`. The password is sent as a salted token, or hex-encoded when the server refuses tokens (Subsonic error 41). `token` is an OpenSubsonic API key (the `apiKeyAuthentication` extension), sent without `user`; a Subsonic `t` token can't be stored, because it changes with each salt.

## Secrets

- `slskd.api_key`, `discogs.token` and the OpenSubsonic password or token come from config **or** env; env wins.
- Tools never echo a secret, only "set / not set".
- When setup writes the config, the file mode is `0600`.

## Paths

- `paths.slskd_downloads` is slskd's downloads directory **as seen from the MCP host**. No slskd-side path is ever configured.
- The Staging folder is `slskd_downloads/staging_subdir`. Each Download is queued with `destination = "<staging_subdir>/<release folder>"`, which slskd resolves relative to its own downloads directory.
- `paths.library` and `paths.slskd_downloads` **must not overlap**: if either is inside the other, it's a validation error. The OpenSubsonic server's music folder should be the Library. Filing copies, then deletes from Staging, so the two may sit on different filesystems; the Library needs room for a whole Release before its Staging copy is deleted and that space freed.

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
4. Library path (overlap rule enforced).
5. OpenSubsonic URL and credentials, checked live.
6. Layout, with a preview of each preset on an example Release.
7. Quality preset; the config stores the raw list:
   - Best available: `[flac-24, flac, mp3-320, mp3-v0]`
   - **CD-quality lossless first (default):** `[flac, flac-24, mp3-320, mp3-v0]`
   - Lossless only: `[flac, flac-24]`
   - Space-saving: `[mp3-320, mp3-v0, aac-256]`
8. Clients to install into.

Then a **summary** and "Change anything?", which opens the advanced steps: genres, `auto_download`, Discogs token, MusicBrainz contact, and passing secrets by env instead.

- **Re-runnable as an editor:** current values are the defaults; `tomlkit` keeps comments and keys it didn't ask about.
- **`setup --template [path]`** writes the full commented template, with `layout` explicit, and no prompts or checks.

**Client registration:**

- Detects Claude Code, Claude Desktop, VS Code, Cursor, Windsurf, Codex, Gemini CLI and opencode.
- Shows the exact change and asks before writing.
- Uses the client's own CLI where one exists (`claude mcp add`, `code --add-mcp`, `codex mcp add`, `gemini mcp add`). Otherwise merges into the client's JSON/JSONC file (opencode's `mcp` key, keeping comments) after writing a `.bak`; if that fails, prints the snippet.
- Updates our existing entry rather than adding a second one.
- The registered command mirrors how setup was launched (`uvx slskd-mcp`, or the absolute path of a `uv tool` / `pipx` install), plus `--config` only when it isn't the default.
- Secrets stay in our config, never in a client's `env` block.
