# MCP tools

From [MCP tool surface](https://github.com/xandreiAThome/slskd-mcp/issues/12).

Workflow-step tools: the server enforces the order of steps (MusicBrainz → genre → duplicate check → search → rank) and hands control back only at decision points. Tagging and moving into the Ready folder are never tools of their own; they happen inside `check_downloads`. **7 tools.**

## Request flow

### `request_release(items[], auto_download?, allow_duplicate?)`

- Up to ~20 items. Each item takes `artist` / `release` / `track` / `mbid` (or a MusicBrainz URL), or a free-text `query` as a fallback.
- The model cleans messy user text into fields first, omitting `artist` when the user only gives a Release or Track name or when a prefix might be a franchise/game/show (soundtracks) rather than the credited artist; `query` is for whatever it can't split and goes to MusicBrainz search as-is.
- `auto_download` per call overrides config in both directions.
- Per-item result, one of:
  - `needs_choice` (see the choice protocol below);
  - `queued` (under `auto_download`);
  - `unavailable` (with near-miss and its saved `unavailable_id`);
  - `flagged` (`missing-release`, with its saved `flag_id`, and a Discogs link or a "search the web" hint);
  - `duplicate_stopped` (`same-release`: the existing copies under `duplicates`, nothing searched or queued);
  - `not_found` (the input isn't a MusicBrainz Release ID or URL, or MusicBrainz has no such Release; not a Flag);
  - `queue_failed` (a single Track's file isn't on the edition the chosen folder fits). An uploader gone offline before the batch is queued is not reported: under `auto_download` the next Candidate is queued, and `unavailable` is returned when none is left ([downloads.md](downloads.md));
  - `error` (a service failed for this item only, with the service name; the other items still return).
- A thin genre is an advisory Flag in the result (with the voting link), never a choice.
- Several items with Candidate choices come back as **one combined table**: the recommended Candidate per Release, with Unavailables and near-misses listed below. The user confirms all at once or swaps rows. A single Release's full shortlist is only expanded on request.
  - The table carries a `confirm_id`: one choice that queues the recommended Candidate of every row not yet decided. To swap a row, `choose` another `choice_id` from that item's own result first; choosing it withdraws the row's other choices, so `confirm_id` leaves that row as chosen. `confirm_id` is `expired` once every row is decided.

### `choose(choice_id, value?, remember?)`

Continues the flow wherever it stopped; may return another `needs_choice`. Besides the per-item results above, it can return `confirmed` (for a table's `confirm_id`: one result per row it queued, by that row's `choice_id`), `expired` (see the choice protocol). When the chosen uploader went offline before the batch was queued, it returns a fallback shortlist (`needs_choice`, kind `fallback`) that leaves that uploader out, or `unavailable` when nobody else qualifies ([downloads.md](downloads.md)). Choosing a fallback whose failed Download was cancelled meanwhile is `expired`. Choice kinds:

| Kind | Raised by |
|---|---|
| Release group | Ambiguous request by fields or free text, or only close matches ([`request-flow.md`](request-flow.md)); each choice shows title, artist, `primary_type` (`Album`, `EP`, or `Single`) and `disambiguation`, and `first_release_date` only when known |
| Duplicate | `other-edition`, `track-elsewhere`, `possible`, `downloading`, `held` ([`duplicates.md`](duplicates.md)); `duplicates` lists them strongest first, and the one choice, `download_anyway`, goes on to the Soulseek search |
| Candidate | The top-N shortlist with quality detail |
| Near-miss | Nothing qualified; accept the best near-miss once |
| Missing-release override | Download a Release missing from MusicBrainz, unchecked (raised by `manage_pending` `download_override`). If nobody shares a folder for it, `download_override` returns `unavailable` with the missing-release `flag_id` and no `unavailable_id`: nothing new is saved, and `download_override` can be called again later |
| Fallback shortlist | After a failed or switched Download ([`downloads.md`](downloads.md)) |

### Choice protocol

- `status: "needs_choice"`, a short `question` for the model to rephrase, and `choices[]`, each with an opaque `choice_id` and the detail to display.
- Choices are held **in memory only** and expire after ~30 min. An expired id is reported as `expired`, and the model re-runs the request rather than queueing from stale results. Choosing one of a set withdraws the rest, so an already-used id is `expired` too.

## Downloads

### `check_downloads(wait_seconds?, download_ids?)`

- `wait_seconds` defaults to 0 and is capped at 30. With a wait, it polls slskd until something settles or the time runs out.
- Tags and files whatever has settled and succeeded, with no second confirmation.
- Each Download is reported with its `actions` and one state:

  | State | Detail |
  |---|---|
  | `in_progress` | percent, speed; `replaces` when it is a fallback queued under `auto_download` in place of a failed Download |
  | `filed` | paths, `edition-adopted`, `quality-mismatch`, `path-collision` and `staging-leftover` notes, advisory Flags |
  | `flagged` | `weak-match`, held in Staging, with beets' reason (Tracks missing, files matching no Track); `missing-release` for an override download, held unchecked; or `filing-failed` after filing failed 3 times in a row ([`filing.md`](filing.md)). Saved as a Flag (`flag_id`) for `list_pending`; the Download itself is reported once |
  | `retrying` | automatic retry of failed files |
  | `awaiting_fallback` | fallback shortlist as a `needs_choice` |
  | `stalled` | which threshold, how long |
  | `duplicate` | the existing copy (`duplicates`), with the actions `discard` and `file_anyway`. Reported until the user picks one |
  | `unavailable` | near-miss |
  | `filing_failed` | every file is in the Staging folder, but filing failed (e.g. the Library isn't writable), with the reason. The import was undone and is tried again on the next check, up to 3 failures in a row; the third is reported `flagged` (`filing-failed`) instead, and the Download is not tried again until the Flag is retried ([`filing.md`](filing.md)). If the undo left files in the Library, they are listed and the Download is not tried again |
  | `failed` | a reason per file, with no fallback: a Succeeded file slskd never moved into Staging, a batch slskd no longer knows, or a failed missing-release override download (no MusicBrainz Release to rank another Candidate by). The record stays until cancelled. Every other failure is `retrying`, `awaiting_fallback` or `unavailable` |

### `manage_download(download_id, action)`

`action` is `cancel | switch | discard | file_anyway`. Usable at any time ("cancel the Björk one"). `switch` returns a fallback shortlist, handled with `choose`. `discard` and `file_anyway` apply only to `duplicate` Downloads (anything else is an error), and a `duplicate` Download can't be switched: `discard` returns `discarded` (the Staging folder deleted), `file_anyway` the Download as `check_downloads` reports it once filed.

## Flags and Unavailables

### `list_pending(kind?, text?, older_than?)`

Entries plus counts per kind. Kinds: `missing-release`, `weak-match`, `filing-failed`, `thin-genre`, `unavailable`, `genre-override`. `text` matches an entry's artist, title or subject, ignoring case; `older_than` is a time (ISO 8601) and keeps entries first raised or seen before it. The counts cover everything waiting, whatever the filters.

### `manage_pending(action, ids | kind | all, …)`

- `retry`: optional `last_tried_before`, and an `mbid` for one entry. Returns the same per-item results as `request_release`, so it leads into `choose`; Unavailables retried together come back with one combined table. Re-importing a staged folder returns `filed` (Library paths and notes), or `flagged` again; or `filing_failed` with the `leftovers` when the undo left files in the Library, and then the Flag is dropped and not tried again ([`filing.md`](filing.md)). A staged `missing-release` retried without an `mbid` resolves its original request again. Retrying a `filing-failed` Flag is one fresh attempt, made now; failing again leaves the Flag with the new reason. The retry files by the same rules as a Download (it checks both the Library index and the Ready folder, adopts an embedded edition, tries the Release-group fallback, and fetches fresh genres): when the Release is already filed, it returns `flagged` with the new reason and the already-filed hint, keeping the Flag; when the Library index cannot be reached, it keeps the Flag and its kind and returns `flagged` with that reason and a retry hint.
- `dismiss`: optional `delete_files`.
- `override_genre` and `remove_override`. `override_genre` takes Release group MBIDs, whether or not a thin-genre Flag is raised on them, or thin-genre Flag IDs, as `ids` (or `kind: thin-genre` / `all`, which pick every thin-genre Flag's Release group) and returns `overridden`; `remove_override` takes Release group MBIDs as `ids` (or `kind: genre-override` / `all`) and returns `override_removed`.
- Retrying a `thin-genre` Flag returns `retagged` (enough votes now: the genres written and the files retagged) or `thin_genre` (still too few; the Flag stays).
- `set_elsewhere_url`: takes one `missing-release` Flag ID as `ids` and an http(s) `url`.
- `download_override`: takes one `missing-release` Flag ID as `ids` (with no staged override download yet). Searches Soulseek unchecked and returns a `needs_choice` (`missing_release_override`, handled with `choose`) or `unavailable` (with the `flag_id`). Only after searching `musicbrainz.org` and getting user approval.

"Pending" is a tool name only, not a glossary term. Behaviour is in [`state.md`](state.md).

## Setup

### `check_setup()`

The health check ([`health-check.md`](health-check.md)). Works with a broken config.

No reload tool, no layout tool, and no genre-mapping tool.

## Rules for every tool

- Results are `structuredContent` plus a short text summary; tools omit `outputSchema` from `list_tools()` to keep upfront client token cost low.
- Errors share one shape: `{"error": {"kind", "message", "file", "key", "service"}}`, with `kind` one of `config`, `service_unavailable`, `auth_rejected`, `not_found`, or `error` for anything else. Config errors carry file, key and problem; service errors carry the service name. Secrets are never echoed.
- Responses end with "N Flags, M Unavailables waiting" when either count isn't zero.
- Tools carry MCP `readOnlyHint` / `destructiveHint` annotations. Destructive or overriding behaviour needs `delete_files` or `allow_duplicate` passed explicitly; there's no confirm token.
- IDs are short and prefixed: `dl-`, `fl-`, `un-`, `c-`. Download and pending IDs are stable in `state.db`; choice IDs last only for the session.
- The MCP server `instructions` explain the overall flow; each tool description says when to call it. No MCP prompts in v1.
