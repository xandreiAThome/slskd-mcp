# Releases and upgrades

How new versions of slskd-mcp are published, and how a user's config and data folder survive an upgrade or a downgrade. Per-area rules live with their area: retired config keys in [`config.md`](config.md), `state.db` in [`state.md`](state.md), learned genre mappings in [`genres.md`](genres.md), `beets.db` in [`filing.md`](filing.md).

## Versions

- `MAJOR.MINOR.PATCH`. While on 0.x, a minor release may break things, but only with an entry under **Upgrade notes** in the changelog.
- The version lives in `pyproject.toml` only. At runtime it is read through `importlib.metadata` (the MusicBrainz User-Agent and `check_setup` use it).

## Changelog

- `CHANGELOG.md` at the repo root, in [Keep a Changelog](https://keepachangelog.com/) format.
- Each release that renames or removes a config key, changes what the data folder holds, or moves the beets pin has an **Upgrade notes** heading that says what the user has to do, if anything.

## Publishing

- Pushing a `vX.Y.Z` tag on `main` runs a GitHub Actions workflow: the full CI, a check that the tag matches the `pyproject.toml` version, a build, and a publish to PyPI through trusted publishing (no API token stored).
- No tag is pushed until the end-to-end smoke test passes; the first published version is a working v1.

## Getting upgrades

- The server never checks for updates: no call to PyPI, no "new version available" message.
- `check_setup` reports the running version.
- The README explains upgrading: `uvx slskd-mcp@latest`, `uv tool upgrade slskd-mcp` or `pipx upgrade slskd-mcp`. A plain `uvx slskd-mcp` keeps running the version it has cached.

## What survives an upgrade

| What | On upgrade | On downgrade |
|---|---|---|
| Config | A renamed or removed key is an error naming its replacement | Keys the older version doesn't know are errors, as usual |
| `state.db` | Migrated automatically, after a backup | Server refuses to start; restore the backup |
| Learned genre mappings | Read as before; format changes bump `version` | A newer `version` is an error; the file is left alone |
| `beets.db` | beets migrates it when the pin moves, after a backup | Restore the backup |

The server never rewrites the config file to migrate it.
