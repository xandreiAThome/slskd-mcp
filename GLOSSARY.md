# slskd-mcp

An MCP server that lets an AI client find, download, and tag music from Soulseek (via slskd) into a **Ready folder** for the user to move into their **Library**, flagging what needs manual MusicBrainz curation.

## Language

### Music

**Track**:
A single recording as it appears on a release; one audio file.
_Avoid_: Song

**Release**:
A specific edition of an album, EP, or single as MusicBrainz models it (e.g. "OK Computer, 1997 UK CD"); the unit that gets tagged.
_Avoid_: Album (when the edition matters)

**Release group**:
The abstract album, EP, or single that groups all its editions (e.g. "OK Computer").
_Avoid_: Album (when the edition doesn't matter)

**Artist credit**:
Who a **Release** or **Track** is credited to, as MusicBrainz lists it: one or more artists, each with the name as credited (which can differ from the artist's own name) and the phrase joining it to the next (e.g. "Kanye West feat. Kid Cudi & Raekwon").
_Avoid_: Artist string, artist list

### Workflow

**Search text**:
One query sent to Soulseek for a wanted **Release** or **Track**. A wanted **Release** has an ordered list of them, from most to least specific, and they are tried in turn until one finds a **Candidate**.
_Avoid_: Fallback search, fallback query

**Candidate**:
One Soulseek user's folder that might hold a wanted **Release**; what gets ranked and offered for download.
_Avoid_: Result, match, source

**Download**:
One **Release** (or single **Track**) queued from one **Candidate**, followed from the moment it is queued until it reaches the **Ready folder** or fails.
_Avoid_: Transfer (one file), job, batch. "Batch" is kept only for slskd's own object, the files queued for one **Download** (`QueuedBatch`, `batch_id`).

**Settled**:
A **Download** whose transfers are done, so no more waiting can change it: filed, flagged, a **Duplicate**, waiting for a **Fallback** choice, **Unavailable**, or failed.
_Avoid_: Finished, done

**Fallback**:
A new **Download** of the same **Release** (or **Track**) from another **Candidate**, after the first **Download** failed. Uploaders that already failed are left out.
_Avoid_: Retry (that is the same **Candidate** again)

**Staging folder**:
Where slskd puts completed downloads before they are tagged.
_Avoid_: Temp folder, downloads folder

**Filing**:
Tagging a staged **Release** (or **Track**) with its MusicBrainz metadata and moving it into the **Ready folder**.
_Avoid_: Importing (beets' word), moving

**Edition fallback**:
If a staged folder does not match the wanted **Release**, **Filing** it as another **Release** in the same **Release group**.
_Avoid_: Release group fallback

**Pinned Release**:
A **Release** that the user names by its MusicBrainz ID. It is filed as exactly that **Release**, with no **Edition fallback**.
_Avoid_: Pinned edition, exact edition

**Ready folder**:
Where tagged, verified **Releases** wait for the user to move into the **Library**.
_Avoid_: Output folder, done folder

**Library**:
The user's organised, curated music collection, read-only to slskd-mcp via the OpenSubsonic server.
_Avoid_: Collection, music folder

**Duplicate**:
A wanted **Release** (or **Track**) that is already in the **Library**, already being downloaded, already in the **Ready folder**, or held in the **Staging folder**. It is either the same **Release**, another edition in the same **Release group**, the same **Track** on another **Release**, or only a possible match by name. Only the same **Release** stops a **Download** outright; the rest are put to the user.
_Avoid_: Copy, already-have

**Flag**:
A report to the user that something needs manual curation on MusicBrainz, such as a missing release or a too-thin genre, or that a staged **Release** keeps failing to tag and needs the cause fixed. A **Flag** is either **blocking** (the **Release** is held in the **Staging folder** until it is resolved) or **advisory** (the **Release** is already in the **Ready folder** and only needs a contribution back to MusicBrainz). The user can dismiss any **Flag**, or clear a thin-genre **Flag** with a **Genre override**.
_Avoid_: Warning, error

**Thin genre**:
A **Release group** for which MusicBrainz has too few voted genres to trust, at most `thin_genre_max`. It is judged on MusicBrainz votes alone. Genres from other sources do not change it.
_Avoid_: Missing genre, weak genre

**Genre override**:
The user's choice to accept a **Release group**'s current genres. While it stays, no thin-genre **Flag** is raised for that **Release group**. The user can remove it.
_Avoid_: Genre accept, genre pin

**Missing-release override**:
An unchecked **Download** of a requested **Release** missing from MusicBrainz, queued after user approval and held in the **Staging folder** under its `missing-release` **Flag**.
_Avoid_: Override download (when referring to the flow as a whole)

**Unavailable**:
A wanted **Track** or **Release** that no Soulseek user is currently sharing; recorded so it can be retried later. Distinct from a **Flag**: nothing to curate, just nothing to download.
_Avoid_: Not found, missing
