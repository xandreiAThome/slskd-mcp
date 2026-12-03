# Out of scope for v1

From the [Wayfinder map](https://github.com/xandreiAThome/slskd-mcp/issues/1).

- **A background daemon** or a watcher on the Staging folder. The client drives everything.
- **Remote storage APIs** (SFTP, S3, a Subsonic server's API) to store or move files. Staging and the Ready folder must be ordinary paths on the MCP host. The OpenSubsonic server is a read-only index only.
- **Writing to MusicBrainz:** adding Releases or genre votes automatically. The tool only Flags; the user curates.
- **Client-specific push** (e.g. Claude Code channels). The server must work with any client.
- **MCP Tasks extension:** deferred; one Download record per task keeps it addable.
- **MCP elicitation** and MCP prompts.
- **Streamable HTTP transport:** stdio only for v1.
- **Auto-filing or moving Releases into the Library, custom Library Layouts, Top-level genre trees, and adopting an existing Library** ([ADR 0004](../adr/0004-tag-into-ready-folder.md)). slskd-mcp tags and normalizes filenames into the Ready folder; the user owns moving Releases into their Library.
- **Last.fm as a genre source** ([Fitting genres to the library and the thin-genre rule](https://github.com/xandreiAThome/slskd-mcp/issues/9)).
- **Triggering an slskd share rescan** after filing ([Detecting duplicates in the Library and staging](https://github.com/xandreiAThome/slskd-mcp/issues/15)).
- **Plex and Jellyfin** as the Library index, and a beets-DB fallback index ([ADR 0002](../adr/0002-opensubsonic-server-as-library-index.md)).
- **Automatic fallback to rejected quality tiers.** A near-miss is accepted only by the user, once.
- **Download history.** Records are deleted when filed, cleared or dismissed.
