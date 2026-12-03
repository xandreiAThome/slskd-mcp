"""The full commented config template that `slskd-mcp setup --template` writes."""

CONFIG_TEMPLATE = """\
# slskd-mcp config. TOML: single-quoted strings are literal, so Windows paths such as
# '\\\\nas\\music' need no escaping. Unknown keys are errors.
#
# Secrets (slskd.api_key, opensubsonic.password or opensubsonic.token, discogs.token) may be
# set here or in env; env wins. Keep this file private (mode 0600).

# Where state.db, beets.db, the generated beets config and the learned genre mappings live.
# On this machine, never inside the Library. Defaults to the platform data folder.
# data_dir = '/home/me/.local/share/slskd-mcp'

# How filed Releases are laid out in the Library: genre-artist-album-year,
# genre-artist-album, artist-album-year, artist-album, or 'custom' (see [layout_custom]).
layout = 'genre-artist-album-year'

# Queue the recommended Candidate without asking, when it is a clear choice.
auto_download = false

[slskd]
url = 'http://localhost:5030'
api_key = ''                         # or SLSKD_API_KEY; needs the ReadWrite role

[paths]
# slskd's downloads directory, as seen from this machine (not from slskd's container).
slskd_downloads = '/music/unsorted'
# The Library. Must not overlap slskd_downloads: neither may be inside the other.
library = '/music/library'
# Downloads are staged in slskd_downloads/staging_subdir before filing.
staging_subdir = 'slskd-mcp'

[opensubsonic]                       # required: the server that indexes the Library
url = 'http://localhost:4533'
user = ''
password = ''                        # or OPENSUBSONIC_PASSWORD
# Or an OpenSubsonic API key instead of user and password:
# token = ''                         # or OPENSUBSONIC_TOKEN

[musicbrainz]
contact = ''                         # optional, added to the User-Agent
thin_genre_votes = 2                 # fewer votes than this and a genre is thin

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

# Only when layout = 'custom': a raw beets path format.
# [layout_custom]
# format = '$albumartist/$album%aunique{}/$track $title'

# Top-level genre → MusicBrainz genres. If present, replaces the shipped table; no merging.
# [genres]
# Electronic = ['techno', 'house', 'ambient', 'idm']

# Passed through to beets, merged last. Keys slskd-mcp owns (paths, plugins, import.*,
# anything about genres...) are refused.
# [beets]
# asciify_paths = true
"""
