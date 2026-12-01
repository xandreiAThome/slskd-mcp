# Out of scope for v1

From the [Wayfinder map](https://github.com/xandreiAThome/slskd-mcp/issues/1).

- **A background daemon** or a watcher on the Staging folder. The client drives everything.
- **Remote storage APIs** (SFTP, S3, a Subsonic server's API) to store or move files. The Library must be ordinary paths on the MCP host. The OpenSubsonic server is a read-only index only.
- **Writing to MusicBrainz:** adding Releases or genre votes automatically. The tool only Flags; the user curates.
- **Client-specific push** (e.g. Claude Code channels). The server must work with any client.
- **MCP Tasks extension:** deferred; one Download record per task keeps it addable.
- **MCP elicitation** and MCP prompts.
- **Streamable HTTP transport:** stdio only for v1.
- **Re-laying out already-filed Releases** when the Layout changes ([Library layout template](https://github.com/xandreiAThome/slskd-mcp/issues/10)).
- **Re-laying out or retagging the existing Library as a server tool.** Done once outside the server with the user's own beets ([MCP tool surface](https://github.com/xandreiAThome/slskd-mcp/issues/12)).
- **Last.fm as a genre source** ([Fitting genres to the library and the thin-genre rule](https://github.com/xandreiAThome/slskd-mcp/issues/9)).
- **Triggering an slskd share rescan** after filing ([Detecting duplicates in the Library and staging](https://github.com/xandreiAThome/slskd-mcp/issues/15)).
- **Plex and Jellyfin** as the Library index, and a beets-DB fallback index ([ADR 0002](../adr/0002-opensubsonic-server-as-library-index.md)).
- **Automatic fallback to rejected quality tiers.** A near-miss is accepted only by the user, once.
- **Download history.** Records are deleted when filed, cleared or dismissed.
