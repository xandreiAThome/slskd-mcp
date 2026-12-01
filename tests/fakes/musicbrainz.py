"""In-memory MusicBrainz: Releases grouped into Release groups."""

from __future__ import annotations

from slskd_mcp.domain import Release


class FakeMusicBrainz:
    def __init__(self) -> None:
        self.releases: dict[str, Release] = {}
        self.lookups: list[str] = []

    def add(self, *releases: Release) -> None:
        for r in releases:
            self.releases[r.id] = r

    async def lookup_release(self, mbid: str) -> Release | None:
        self.lookups.append(mbid)
        return self.releases.get(mbid)

    async def release_group_releases(self, release_group_id: str) -> tuple[Release, ...]:
        return tuple(r for r in self.releases.values() if r.release_group_id == release_group_id)
