# slskd-mcp

## Code

- **Spec:** `docs/spec/README.md`, plus the spec files your ticket links.
- **Code organization:** read `docs/code-organization.md` before adding a module, moving code, or importing across packages. It holds the package layout, dependency direction, seams, and where tests and fixtures go.

## Agent skills

### Issue tracker

Issues live in GitHub Issues for `xandreiAThome/slskd-mcp` (via the `gh` CLI). See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Code review

When a skill's steps call `code-review`, they mean the standards-and-spec review: invoke it by its full name, `mattpocock-skills:code-review`.

### Pull requests

Always use the `pr` skill when writing or updating a pull request body.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
