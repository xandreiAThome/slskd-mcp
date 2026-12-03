# slskd-mcp

An MCP server that lets an AI client find, download, tag and file music from Soulseek (via slskd) into a personal music library, flagging what needs manual MusicBrainz curation.

## Language

### Music

**Track**:
A single recording as it appears on a release; one audio file.
_Avoid_: Song

**Release**:
A specific edition of an album as MusicBrainz models it (e.g. "OK Computer, 1997 UK CD"); the unit that gets tagged.
_Avoid_: Album (when the edition matters)

**Release group**:
The abstract album that groups all its editions (e.g. "OK Computer").
_Avoid_: Album (when the edition doesn't matter)

**Artist credit**:
Who a Release or Track is credited to, as MusicBrainz lists it: one or more artists, each with the name as credited (which can differ from the artist's own name) and the phrase joining it to the next (e.g. "Kanye West feat. Kid Cudi & Raekwon").
_Avoid_: Artist string, artist list

**Top-level genre**:
One of the user's configured broad genres; specific genres (e.g. "art rock") are fitted into one, and it forms the first folder level of the Library when the Layout includes genre.
_Avoid_: Genre folder, main genre, category

### Workflow

**Candidate**:
One Soulseek user's folder that might hold a wanted Release; what gets ranked and offered for download.
_Avoid_: Result, match, source

**Download**:
One Release (or single Track) queued from one Candidate, followed from the moment it is queued until it is filed or fails.
_Avoid_: Transfer (one file), job, batch. "Batch" is kept only for slskd's own object, the files queued for one Download (`QueuedBatch`, `batch_id`).

**Staging folder**:
Where slskd puts completed downloads before they are tagged and filed.
_Avoid_: Temp folder, downloads folder

**Library**:
The organised, curated music collection, arranged by the chosen Layout.
_Avoid_: Collection, music folder

**Layout**:
How the Library's folders and filenames are arranged, picked from a small set of presets (e.g. genre, then artist, then release with year).
_Avoid_: Folder structure, path format, template

**Duplicate**:
A wanted Release (or Track) that is already in the Library, already being downloaded, or already held in the Staging folder. It is either the same Release, another edition in the same Release group, the same Track on another Release, or only a possible match by name. Only the same Release stops a Download outright; the rest are put to the user.
_Avoid_: Copy, already-have

**Flag**:
A report to the user that something needs manual curation on MusicBrainz, such as a missing release or a too-thin genre, or that a staged Release keeps failing to file and needs the cause fixed. A Flag is either **blocking** (the Release is held in the Staging folder until it is resolved) or **advisory** (the Release is already filed and only needs a contribution back to MusicBrainz). The user can dismiss any Flag, or override a thin-genre Flag to accept the current genres.
_Avoid_: Warning, error

**Unavailable**:
A wanted track or release that no Soulseek user is currently sharing; recorded so it can be retried later. Distinct from a Flag: nothing to curate, just nothing to download.
_Avoid_: Not found, missing
