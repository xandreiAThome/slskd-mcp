# Downloads

From [slskd HTTP API: search, download, and completion](https://github.com/xandreiAThome/slskd-mcp/issues/2), [Waiting for downloads to finish within a conversation](https://github.com/xandreiAThome/slskd-mcp/issues/8) and [Handling failed and stalled Downloads](https://github.com/xandreiAThome/slskd-mcp/issues/14).

A **Download** is one Release (or single Track) queued from one Candidate, followed until it is filed or fails.

## Queueing

- One slskd batch per Download: `POST /api/v0/transfers/downloads/batches` with the Candidate's files and `options.destination = "<staging_subdir>/<release folder>"`. `externalId` is set to the MusicBrainz Release ID, but nothing depends on it: slskd 0.26.2 accepts it without returning it on the batch.
- A **Download record** is saved in `state.db` ([`state.md`](state.md)): slskd batch ID, MusicBrainz Release ID, staging subfolder (relative to the Staging root), Candidate summary, Top-level genre, queued-at time, `auto_download` flag, last-seen byte counts and times.
- Queueing clears any Unavailable for the same Release or Track.

## The status check and background poller

`check_downloads` ([`tools.md`](tools.md)) is how the client inspects progress and collects outcomes. There is no push, no progress notification and no long blocking wait. It works in a later conversation, because records are saved.

While the MCP server is running, an **in-process background poller** ([ADR 0005](../adr/0005-in-process-download-poller.md)) drives the same retry, fallback, and filing state machine automatically without waiting for `check_downloads`:

- **Zero idle cost:** sleeps on an `asyncio.Event` (0% CPU, 0 HTTP requests) when `state.db` has no active Downloads; wakes on server startup (if active Downloads exist) or whenever a Download is queued; terminates cleanly when the MCP client closes.
- **Cadence:** polls every 5s for the first 30s after queueing, then backs off to 20s while transfers are running or queued.
- **One-time reporting:** background outcomes (`replaces`, `filed`, `flagged`, `unavailable`, `duplicate`) are buffered in memory and reported once on the next `check_downloads` call before being cleared.
- **Concurrency:** a per-Download `asyncio.Lock` serializes the background poller, `check_downloads`, and `manage_download`.

For each Download it polls `GET /transfers/downloads/batches/{id}` and decides:

- **Settled:** every transfer's state contains `Completed`. A transfer slskd will still retry itself (its own download retry attempts) goes back to `Queued, Locally` between attempts, so only `Completed` is final.
- **Succeeded:** every transfer is `Completed, Succeeded`, the enqueue `failures` list was empty, and every expected file exists in the staging subfolder (re-checked briefly, because slskd marks Succeeded slightly before moving the file).
- **Failed:** settled but not succeeded, with a reason per file.

  **A Succeeded file missing from Staging is a failed file.** slskd 0.26.2 marks a transfer `Completed, Succeeded` even when moving the file into the destination fails, and leaves the move's error in `exception`: a real history had 32 with `Access to the path '…' is denied.`. A Succeeded file still missing after the brief re-check is a failed file. Its reason is `slskd reports it done, but it's not in the Staging folder`, followed by slskd's `exception` when there is one. It is not retried, and it stops any other failed file in the Download from being retried: a permissions error on the MCP host fails again from any uploader. For the same reason there is no fallback to a new Candidate (Failures step 2): the Download is failed straight away, with no retry and no fallback. It is never filed and never raises a Flag.
- **Stalled:** not settled, and no bytes have moved for a while:
  - `stall_after` (default 30 min): started, but no bytes moving;
  - `queue_stall_after` (default 6 h): still remotely queued, never started.

  Measured from the latest of the queued-at time, when bytes were last seen moving (the saved byte count grew) and slskd's `startedAt` of a transfer in the latest batch. `stall_after` applies once any transfer has started, else `queue_stall_after`. A retry starts the measure again. Both take a duration: a whole number and `s`, `m`, `h` or `d`.

A succeeded Download is tagged and filed in the same call ([`filing.md`](filing.md)). Its record is deleted once filed; Flags it raised live on as Flags.

## Failures

**A partial Release is never filed.** If any file fails, the whole Download is failed. A failure never raises a Flag.

1. **Retry from the same Candidate, automatically**, `retry_failed_files` times (default 1). Re-enqueue only the failed files (re-POST the same filename and size; there's no retry endpoint). slskd accepts the re-POST of a finished file: it is a new transfer in the new batch, starting at `Requested` or `Queued, Locally`, and the old record stays in its old batch. Files that already arrived are kept. Only these are retried: `Completed, Errored`, `Completed, TimedOut`, and `Rejected` with a queue-full reason. Other `Rejected` reasons ("File not shared", "Banned"…), `Aborted`, `Cancelled` and a final state slskd-mcp doesn't recognise go straight to step 2. Files slskd refused to queue (the batch's enqueue failures) are not retried either: they fail the Download. Nor are Succeeded files slskd never moved into Staging (see **Failed** above). A reason counts as queue-full when its `exception` text contains "Too many files", "Too many megabytes", "Queue full" or "Queue is full" (any case). slskd prefixes the uploader's reason, so a real one reads `Transfer rejected: Too many files` ([`verify.md`](verify.md) #6). "Too many files" and "Too many megabytes" are what slskd and Nicotine+ send for a full queue; "Queue full" and "Queue is full" have not been seen. slskd also sends "Too many files this week", "Too many files today", "Too many megabytes this week" and "Too many megabytes today" for its weekly and daily per-user limits (`slskd/slskd` `src/slskd/Application.cs`). A reason that ends in "this week" or "today" is not queue-full: a retry from the same uploader in the same run won't get past it, so it is a plain rejection and goes straight to step 2. The same `exception` text can end either `Errored` or `TimedOut` (`Inactivity timeout of 30000 milliseconds was reached`), so the state decides, not the text. If any failed file is not retryable, none is retried. A retry is a new slskd batch for the same Download, into the same staging subfolder.
2. **Fallback to a new Candidate.** First reuses the remaining ranked Candidates kept in memory from the initial Soulseek search while fresh (leaving out every uploader that already failed for this Release); falls back to a fresh Soulseek search (ranked by the normal rules against the edition the failed Download was queued as) only when the cached shortlist is exhausted, stale, or after a server restart. Confirm-first by default (`awaiting_fallback` with a fallback shortlist, kept in memory like every choice; once it expires or the server restarts, the next status check searches again); with `auto_download` (whether from `config.auto_download` or persisted from per-call `request_release(auto_download=true)`), the top Candidate is queued. A Download failed by a Succeeded file slskd never moved into Staging gets no fallback (see **Failed** above), and neither does a failed missing-release override download: it has no MusicBrainz Release to rank another Candidate against. Both stay `failed` until cancelled.

   An uploader that has gone offline by the time its batch is queued is left out the same way, and the next Candidate is tried (under `auto_download`) or the others are offered again; it doesn't count as a failed Candidate.
3. **Unavailable** when the search for a Fallback finds nothing qualifying, or when `max_fallbacks` (default 3) Candidates have failed (then no search is made; with `max_fallbacks = 0` the first failure is Unavailable). Each Candidate tried increments the Unavailable's `attempts`: the third failed Candidate gives `attempts = 3`.

**One Download per Candidate.** A fallback is a **new** Download with its own record. The failed Download's staging subfolder and record are deleted when the fallback is queued or the Release is marked Unavailable. Only the attempt count and the excluded uploaders link the attempts.

## Stalled

Never acted on automatically, even under `auto_download`. The status check reports it and offers:

- **wait:** do nothing;
- **cancel:** see below;
- **switch:** cancel, then run the fallback (step 2).

## Cancel

Cancels the slskd transfers still underway (`DELETE /api/v0/transfers/downloads/{username}/{id}`), deletes the Download's staging subfolder with any partial files in it, and deletes the record. Whether slskd also deletes its own incomplete file is unverified ([`verify.md`](verify.md) #7).

**Switch** cancels the same way, then runs the fallback (step 2) with the switched-from uploader left out, always as a fallback shortlist, even under `auto_download`. It counts as a failed Candidate. The record stays (`awaiting_fallback`) until a fallback is queued. A missing-release override download can only be cancelled.

## Duplicate at filing

See [`duplicates.md`](duplicates.md): a filing-time same-Release hit ends the Download in the `duplicate` state, held in Staging until the user picks `discard` or `file_anyway`.

## MCP Tasks

Not in v1. Keep it addable: one Download record maps to one task, and the filing logic is shared with the status check.
