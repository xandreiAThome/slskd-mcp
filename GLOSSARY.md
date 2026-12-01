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

**Top-level genre**:
One of the user's configured broad genres that forms the first folder level of the Library; specific genres (e.g. "art rock") are fitted into one.
_Avoid_: Genre folder, main genre, category

### Workflow

**Candidate**:
One Soulseek user's folder that might hold a wanted Release; what gets ranked and offered for download.
_Avoid_: Result, match, source

**Download**:
One Release (or single Track) queued from one Candidate, followed from the moment it is queued until it is filed or fails.
_Avoid_: Transfer (one file), job, batch

**Staging folder**:
Where slskd puts completed downloads before they are tagged and filed.
_Avoid_: Temp folder, downloads folder

**Library**:
The organised, curated music collection, laid out by genre then artist.
_Avoid_: Collection, music folder

**Flag**:
A report to the user that something needs manual curation on MusicBrainz, such as a missing release or a too-thin genre.
_Avoid_: Warning, error

**Unavailable**:
A wanted track or release that no Soulseek user is currently sharing; recorded so it can be retried later. Distinct from a Flag: nothing to curate, just nothing to download.
_Avoid_: Not found, missing
