"""The full commented config template that `slskd-mcp setup --template` writes."""

CONFIG_TEMPLATE = """\
# slskd-mcp config. TOML: single-quoted strings are literal, so Windows paths such as
# '\\\\nas\\music' need no escaping. Unknown keys are errors.
#
# Secrets (slskd.api_key, opensubsonic.password or opensubsonic.token, discogs.token) may be
# set here or in env; env wins. Keep this file private (mode 0600).

# Where state.db lives. On this machine, never inside the Library.
# Defaults to the platform data folder.
# data_dir = '/home/me/.local/share/slskd-mcp'

# Queue the recommended Candidate without asking, when it is a clear choice.
auto_download = false

[slskd]
url = 'http://localhost:5030'
api_key = ''                         # or SLSKD_API_KEY; needs the ReadWrite role

[paths]
# slskd's downloads directory, as seen from this machine (not from slskd's container).
slskd_downloads = '/music/unsorted'
# Downloads are staged in slskd_downloads/staging_subdir before tagging.
staging_subdir = 'slskd-mcp'
# Where tagged, renamed Releases land. Defaults to <slskd_downloads>/ready.
# Must not overlap the Staging folder: neither may be inside the other.
# ready = '/music/unsorted/ready'

[opensubsonic]                       # required: the server that indexes the Library
url = 'http://localhost:4533'
user = ''
password = ''                        # or OPENSUBSONIC_PASSWORD
# Or an OpenSubsonic API key instead of user and password:
# token = ''                         # or OPENSUBSONIC_TOKEN

[musicbrainz]
contact = ''                         # optional, added to the User-Agent
thin_genre_max = 1                   # raise thin-genre Flag when at most this many genres are voted
preferred_countries = ['XW']         # preferred Release countries in priority order; [] disables

[discogs]
# token = ''                         # optional, or DISCOGS_TOKEN; without one, never called

[download]
# Accepted quality tiers, best first.
quality = ['flac', 'flac-24', 'mp3-320', 'mp3-v0']
duration_tolerance = 5               # seconds a Track may differ from MusicBrainz
shortlist_size = 5                   # Candidates offered in a choice
stall_after = '30m'                  # started, but no bytes moving for this long
queue_stall_after = '6h'             # queued remotely, never started, for this long
retry_failed_files = 1
max_fallbacks = 3                    # Candidates that may fail before a Release is Unavailable

# Passed through to beets, merged last. Keys slskd-mcp owns (paths, plugins, import.*,
# anything about genres...) are refused.
# [beets]
# asciify_paths = true
"""
