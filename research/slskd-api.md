# slskd HTTP API: search, download, and completion

Research for [#2](https://github.com/xandreiAThome/slskd-mcp/issues/2). It answers what slskd's HTTP API offers for the download workflow and what its results look like.

**Version researched:** slskd `master` at commit [`64773ef`](https://github.com/slskd/slskd/tree/64773ef2c80cc2f098016f1f3570aa8760635f64) (2026-11-29). The latest release is **0.26.2** (2026-10-23). Everything below, including transfer batches, is already in released versions: batches, retries and the destination template shipped in [0.26.0](https://github.com/slskd/slskd/releases/tag/0.26.0) (PRs [#1664](https://github.com/slskd/slskd/pull/1664) and [#1720](https://github.com/slskd/slskd/pull/1720)). The batch DTO is present at the [0.26.2 tag](https://github.com/slskd/slskd/blob/0.26.2/src/slskd/Transfers/API/DTO/EnqueueDownloadBatchRequest.cs).

## TL;DR for downstream decisions

1. **Auth:** send an API key in the `X-API-Key` header. The key needs the `ReadWrite` or `Administrator` role to search or enqueue. Configured keys default to `ReadOnly`, and the primary `SLSKD_API_KEY` defaults to `Administrator`.
2. **API version:** the base path is `/api/v0/...`. Every controller is `[ApiVersion("0")]`, so there is no stable-API promise, and the OpenAPI spec exists only when `feature.swagger: true` is set.
3. **Search is asynchronous:**
   - Start it with `POST /api/v0/searches`. You can supply your own `id`.
   - Poll `GET /api/v0/searches/{id}` until `isComplete` is true.
   - Then fetch `GET /api/v0/searches/{id}/responses`.
   - **Responses only become available once the search completes.** While it runs, only the counts are updated.
4. **A whole Release in one step:** `POST /api/v0/transfers/downloads/batches` takes `{ id?, searchId?, username, files:[{filename,size}], options:{ destination?, externalId? } }`. Every file must come from one user. `options.destination` is a path **relative to slskd's downloads directory**, and it overrides every other placement rule. This lets us choose a predictable folder per Release inside the Staging folder.
5. **Completion:**
   - Fetch the batch with `GET /api/v0/transfers/downloads/batches/{id}`. It returns the batch and its `transfers`.
   - The Release is done when every transfer's `state` contains `Completed`. It succeeded only if every state is exactly `"Completed, Succeeded"`.
   - The batch itself has **no aggregate status**, so the MCP server has to compute it.
   - Watch for two traps. Files rejected at enqueue time show up in the response's `failures` and are never added to the batch. And the state turns `Succeeded` slightly **before** the file is moved out of the incomplete folder.
6. **Paths:** the Transfer API returns **no local path**. The final path is `<slskd downloads dir>/<destination>/<remote basename>`. It can be renamed (a number is appended) if that name already exists. slskd's downloads directory is a path on the slskd host. The MCP server must map it to its own Staging folder path through config.
7. **Client libraries:**
   - Python: [`slskd-api`](https://github.com/bigoulours/slskd-python-api) is maintained but has **no batch support**.
   - TypeScript: [`slskd-client`](https://github.com/gwenoleR/slskd-client) is small, has 2 stars and has been inactive since Dec 2025.
   - The API is small enough to call directly over HTTP.

## 1. Auth and versioning

- **API keys.** A key goes in the `X-API-Key` header. Keys are 16–255 characters and can be limited by CIDR. A primary key can be set with `-k`/`SLSKD_API_KEY` and defaults to role `Administrator`. Keys under `web.authentication.api_keys` default to `ReadOnly`. ([docs/config.md § API Keys](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/docs/config.md#api-keys))
- **Login (JWT).** `POST /api/v0/session` with a username and password returns a JWT. It is used as `Authorization: Bearer …`. The default TTL is 7 days, and if no `jwt.key` is set, a random key is generated at each start, which invalidates tokens on restart. ([docs/config.md § JWT](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/docs/config.md#jwt-json-web-token), [SessionController.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Core/API/Controllers/SessionController.cs))
- **Roles.** Starting a search, enqueueing, cancelling, and browsing a user's directory all need `AuthRole.ReadWriteOrAdministrator`. Reading searches and transfers is allowed with any authenticated role. ([SearchesController.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Search/API/Controllers/SearchesController.cs), [TransfersController.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Transfers/API/Controllers/TransfersController.cs), [UsersController.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Users/API/Controllers/UsersController.cs))
- **Auth can be disabled** (`-X`/`SLSKD_NO_AUTH`). The docs advise against sending API keys over plain HTTP without CIDR filtering. ([docs/config.md](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/docs/config.md#cautions))
- **Versioning.** Routes are `api/v{version:apiVersion}/[controller]` with `[ApiVersion("0")]`, so every path starts with `/api/v0/`. ([SearchesController.cs#L50-L51](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Search/API/Controllers/SearchesController.cs#L50-L51)) Version 0 signals no stability guarantee. For example, the per-user enqueue endpoint is already `[Obsolete("Will be phased out in future versions; use batches")]`.
- **OpenAPI/Swagger.** It is published at `/swagger` only when `feature.swagger: true` / `--swagger` / `SLSKD_SWAGGER` is set, and that setting defaults to `false`. ([docs/config.md § Features](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/docs/config.md#features), [Program.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Program.cs)) No static spec file is checked into the repo.
- **JSON shape.** Responses use camelCase, and enums are serialized as strings with `JsonStringEnumConverter`. **Flags enums serialize as comma-joined names**, e.g. `"Completed, Succeeded"` or `"Queued, Remotely"`. ([Program.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Program.cs), [web/src/lib/transfers.js#L79-L86](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/web/src/lib/transfers.js#L79-L86))
- `GET /api/v0/application/version` and `GET /api/v0/options` work with any role. `options` returns the redacted current config, including `directories.downloads`. ([ApplicationController.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Core/API/Controllers/ApplicationController.cs), [OptionsController.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Core/API/Controllers/OptionsController.cs))

## 2. Search

### Endpoints ([SearchesController.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Search/API/Controllers/SearchesController.cs))

| Method and path | Purpose |
|-|-|
| `POST /api/v0/searches` | Start a search. Returns `200` with the `Search` record right away, while the search runs in the background. |
| `GET /api/v0/searches/{id}?includeResponses=false` | Get the search state. |
| `GET /api/v0/searches/{id}/responses` | Get the response array only. |
| `GET /api/v0/searches` | List all searches, without responses. |
| `PUT /api/v0/searches/{id}` | Cancel a running search. |
| `DELETE /api/v0/searches/{id}` | Delete a search record. |

`POST` is protected by a process-wide `SemaphoreSlim(1,1)`. If another search *start* is in progress at the same moment, it returns **429** ("Only one concurrent operation is permitted"). This throttles only the start call, not searches that are already running.

### Request body ([SearchRequest.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Search/API/DTO/SearchRequest.cs))

| Field | Default | Notes |
|-|-|-|
| `searchText` | (required) | Must not be blank. |
| `id` | new GUID | Supply your own to skip reading it back. |
| `searchTimeout` | 15 s (min 5) | Measured from the *last response*, so it is an inactivity timeout. |
| `responseLimit` | 100 | Ends the search with `ResponseLimitReached`. |
| `fileLimit` | 10,000 | Ends the search with `FileLimitReached`. |
| `filterResponses` | true | |
| `maximumPeerQueueLength` | 1,000,000 | Drops peers whose queue is longer than this. |
| `minimumPeerUploadSpeed` | 0 | |
| `minimumResponseFileCount` | 1 | |

### Lifecycle ([SearchService.cs#L240-L380](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Search/SearchService.cs#L240-L380))

- The record is created in state `Requested`, then moves through Soulseek.NET's `SearchStates`. That is a flags enum: `None 0, Requested 1, InProgress 2, Completed 4, Cancelled 8, TimedOut 16, ResponseLimitReached 32, FileLimitReached 64, Errored 128, Queued 256` ([Soulseek.NET SearchStates.cs](https://github.com/jpdillingham/Soulseek.NET/blob/master/src/SearchStates.cs)).
- A finished search always has `Completed` set, plus a reason, e.g. `"Completed, TimedOut"`, `"Completed, ResponseLimitReached"`, `"Completed, Cancelled"` or `"Completed, Errored"`. The record has a computed `isComplete` (`State.HasFlag(Completed)`) ([Search.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Search/Types/Search.cs)).
- While the search runs, only `responseCount`, `fileCount` and `lockedFileCount` are updated, at most every 250 ms. **`responses` is filled in only when the search finishes**, with `search.Responses = responses.Select(...)` and then `Update(search)`. So the right pattern is to poll until `isComplete` and then read the responses. Cancelling early with `PUT` also finalizes the responses gathered so far.
- Completed searches are deleted after `retention.search` minutes (the docs example uses 1440). ([docs/config.md § Data Retention](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/docs/config.md#data-retention))
- slskd also pushes these updates over SignalR (`SearchHub`), but responses are left out of the broadcasts. Polling over REST is simpler for an MCP server.

### Search `Response` shape ([Response.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Search/Types/Response.cs), [File.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Search/Types/File.cs))

```jsonc
// GET /api/v0/searches/{id}/responses -> Response[]
{
  "username": "bob",
  "token": 123,
  "hasFreeUploadSlot": true,
  "queueLength": 0,          // long
  "uploadSpeed": 2400000,    // int, as the peer reports it (bytes/s)
  "fileCount": 12,
  "lockedFileCount": 0,
  "files": [{
    "filename": "@@abcde\\Music\\Artist\\Album (1997) [FLAC]\\01 - Track.flac", // full remote path, backslashes
    "size": 31457280,        // bytes
    "extension": "flac",
    "bitRate": null,         // int? kbps
    "bitDepth": 16,          // int?
    "sampleRate": 44100,     // int?
    "length": 245,           // int? seconds
    "isVariableBitRate": null,
    "code": 1,
    "isLocked": false
  }],
  "lockedFiles": [ /* same shape; not downloadable */ ]
}
```

Results are grouped **per user, not per folder**. To get Release candidates, the MCP server has to group `files` by the remote directory, meaning the part of `filename` before the last `\`. The audio attributes are nullable because peers report them inconsistently. Lossless files usually have `bitDepth`/`sampleRate`, and lossy files usually have `bitRate`.

**Search results can be a partial view of a folder.** A peer returns only the files that match the query terms. To list a whole Release folder before enqueueing (for example to catch cover art, a missing track or a cue file), call `POST /api/v0/users/{username}/directory` with `{ "directory": "<remote dir>" }`. It returns the Soulseek `Directory` with every file in that folder, needs the ReadWrite role, and returns 404 if the user is offline. ([UsersController.cs#L180-L212](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Users/API/Controllers/UsersController.cs#L180-L212)) `GET /api/v0/users/{username}/browse` returns the user's whole share, but it is slow and heavy.

## 3. Enqueueing a whole folder (a Release) in one step

### Batch endpoint (preferred) ([TransfersController.cs#L291-L436](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Transfers/API/Controllers/TransfersController.cs#L291-L436), [EnqueueDownloadBatchRequest.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Transfers/API/DTO/EnqueueDownloadBatchRequest.cs))

```jsonc
POST /api/v0/transfers/downloads/batches
{
  "id": "<guid, optional; generated if omitted>",
  "searchId": "<guid of the originating search, optional>",
  "username": "bob",                         // one user per batch
  "files": [ { "filename": "<remote path exactly as in the search result>", "size": 31457280 } ],
  "options": {
    "destination": "slskd-mcp/<release-id>",  // optional; RELATIVE to slskd's downloads dir; no "..", not absolute
    "externalId": "<any string, optional>"    // e.g. MusicBrainz release MBID
  }
}
```

- Validation: at least one file is required, and filenames must be unique and must not use path traversal. `size` is required.
- It returns `EnqueueDownloadBatchResponse { batch, failures: [{ filename, message }] }`. The status code depends on the outcome:
  - **201**: every file was enqueued.
  - **207**: some files were enqueued and some failed.
  - **200**: every file failed. The batch record is still created.
  - **404**: the user is offline or blacklisted.
  - **409**: the batch `id` already exists.
  - **429**: more than 2 enqueue calls are running at once (`SemaphoreSlim(2,2)`).
- Files that are already queued or in progress from that user are **dropped as failures** and are not added again. A failed file *may or may not* have a Transfer record ([code comments](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Transfers/API/Controllers/TransfersController.cs#L374-L392), [Batch.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Transfers/Types/Batch.cs)). So the MCP server should treat `failures` as authoritative for files that were never queued.
- The batch is described as "a lightweight association". It stores `id`, `searchId`, `username`, `direction`, `createdAt`, `options` and `transfers`, with **no aggregate progress or status fields** (this is planned, per the comment in Batch.cs).
- `POST /api/v0/transfers/downloads/{username}` (body `[{filename,size}]`) is the **obsolete** per-user enqueue. It returns `201 {enqueued, failed}` and has no batch id or destination.

### Where files land ([DownloadService.cs#L754-L896](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Transfers/Downloads/DownloadService.cs#L754-L896), [#L1487-L1512](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Transfers/Downloads/DownloadService.cs#L1487-L1512))

- The final directory is `Directories.Downloads` + a subdirectory.
- The subdirectory is the batch's `options.destination` if one was given ("takes precedence over all"). Otherwise it is the configured template `transfers.download.destination.subdirectory`, which defaults to `${SOURCE_DIRECTORY}`, the remote parent folder name.
- The template tokens are `SOURCE_USERNAME`, `SOURCE_PATH`, `SOURCE_DIRECTORY`, `BATCH_ID`, `BATCH_EXTERNAL_ID`, `SEARCH_ID` and `SEARCH_TEXT` ([0.26.0 release notes](https://github.com/slskd/slskd/releases/tag/0.26.0)). The template `{}` puts files directly in the root of the downloads directory.
- The filename is the remote basename. If the file already exists, `transfers.download.destination.exists` decides what happens. The default is `rename`, which "appends a number". `overwrite` replaces the file.
- `options.destination` is sanitized (invalid characters become `_`) and must be relative with no traversal.
- **So if each Release gets a unique `destination` (e.g. built from the batch id or MBID), its files land in a predictable folder of their own: `<downloads>/<destination>/`.** Using `${BATCH_ID}`/`${BATCH_EXTERNAL_ID}` in the global template has the same effect but needs a change to the slskd config.

## 4. Transfer status

### Endpoints ([TransfersController.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Transfers/API/Controllers/TransfersController.cs))

| Method and path | Purpose |
|-|-|
| `GET /api/v0/transfers/downloads/batches/{id}` | A batch with its `transfers`. **This is the main poll.** |
| `GET /api/v0/transfers/downloads?includeRemoved=false` | Every download, as `[{ username, directories:[{ directory, fileCount, files: Transfer[] }] }]`. |
| `GET /api/v0/transfers/downloads/{username}` | One user's downloads, in the same grouped shape. Returns 404 if there are none. |
| `GET /api/v0/transfers/downloads/{username}/{id}` | A single Transfer. |
| `GET /api/v0/transfers/downloads/{username}/{id}/position` | Refreshes the place in the remote queue, which the source says "may be wildly inaccurate". |
| `DELETE /api/v0/transfers/downloads/{username}/{id}?remove=bool` | Cancel a transfer, and optionally hide it. |
| `DELETE /api/v0/transfers/downloads/all/completed` | Clear every finished transfer from the list. |

### `Transfer` shape ([Transfer.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Transfers/Types/Transfer.cs))

The fields are:
- identity: `id`, `batchId`, `username`, `direction`, `filename` (the remote path)
- progress: `size`, `state`, `bytesTransferred`, `averageSpeed`, `bytesRemaining`, `percentComplete`, `elapsedTime`, `remainingTime`, `placeInQueue`
- timing: `requestedAt`, `enqueuedAt`, `startedAt`, `endedAt` (always set once the transfer reaches a terminal state)
- failure and retry: `exception` (a string, null on success), `attempts`, `nextAttemptAt`
- `removed`

**There is no local or destination path field.**

### States ([TransferStateCategories.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Transfers/Types/TransferStateCategories.cs))

The values of the flags enum `TransferStates` are `None 0, Requested 1, Queued 2, Initializing 4, InProgress 8, Completed 16, Succeeded 32, Cancelled 64, TimedOut 128, Errored 256, Rejected 512, Aborted 1024, Locally 2048, Remotely 4096`. slskd groups them like this:

| Category | Serialized `state` values |
|-|-|
| Queued | `Requested`, `Queued`, `Queued, Locally`, `Queued, Remotely` |
| In progress | `Initializing`, `InProgress` |
| **Successful** | `Completed, Succeeded` |
| **Failed** | `Completed, Cancelled`, `Completed, TimedOut`, `Completed, Errored`, `Completed, Rejected`, `Completed, Aborted` |

### Retries ([docs/config.md § Retry Behavior](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/docs/config.md#retry-behavior), [DownloadService.cs#L1211-L1461](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Transfers/Downloads/DownloadService.cs#L1211-L1461))

- slskd retries failed downloads automatically. The settings are `transfers.download.retry.{attempts: 3, delay: 5000, max_delay: 60000, partial: resume|overwrite}`, with exponential backoff. By default a retry resumes from the size of the partial file.
- `attempts` and `nextAttemptAt` on the Transfer show the retry progress. A transfer reaches a terminal Failed state only after its retries run out.
- These exceptions are **never retried**: `OperationCanceledException`, `TransferRejectedException` (the peer said no), `DuplicateTransferException` and `TransferSizeMismatchException`.
- slskd has **no retry from another user**. That belongs to the MCP server's policy for partial or failed downloads, which is still open in #1.

### "Is the Release fully downloaded?"

These are the rules to implement:

1. Treat the enqueue response's `failures` as "never queued".
2. Poll `GET …/batches/{id}`. The batch is **settled** when every transfer in `batch.transfers` has `Completed` in its `state`. It **succeeded** when, in addition, every state is `Completed, Succeeded`, and `failures` was empty, or the failed files were optional.
3. **There is a race.** The transfer record is saved as `Completed, Succeeded` (line ~1475) *before* the file is moved from the incomplete folder to the downloads directory (line ~1505). Before tagging, check that the expected files exist under the Staging folder path, or wait briefly and retry.
4. Alternative push signals: slskd emits `DownloadFileComplete` events, carrying `localFilename` and `remoteFilename`, and `DownloadDirectoryComplete` events, carrying `localDirectoryName` and `remoteDirectoryName`. They can reach **webhooks or scripts** ([Events.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Events/Types/Events.cs), [docs/config.md § Integrations](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/docs/config.md#integrations)). Using them needs a listener, which the "no daemon" decision rules out. `DownloadDirectoryComplete` uses a heuristic, "no pending downloads from this user in this remote directory" ([DownloadService.cs#L1534-L1552](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Transfers/Downloads/DownloadService.cs#L1534-L1552)), so polling the batch is the more reliable signal anyway.

Retention: succeeded download records are hidden after 1440 minutes and errored ones after 2 weeks in the docs example. Completed *files* on disk can also be auto-deleted after `retention.files.complete`. **The Staging folder must not be subject to that setting**, or slskd's `downloads` must be moved out of it promptly. ([docs/config.md § Data Retention](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/docs/config.md#data-retention))

## 5. Paths: what slskd sees and what the MCP host sees

- `directories.downloads` (`-o`/`SLSKD_DOWNLOADS_DIR`) and `directories.incomplete` (`--incomplete`/`SLSKD_INCOMPLETE_DIR`) default to `APP_DIR/downloads` and `APP_DIR/incomplete`. ([docs/config.md § Incomplete and Downloads](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/docs/config.md#incomplete-and-downloads))
- Paths are always **paths in slskd's own filesystem**, which inside Docker are container paths. Only the events/webhooks (`localFilename`) and `GET /api/v0/options` (`directories.downloads`) expose them. The Transfer API does not.
- So the MCP server should:
  - **compute** where a Release ended up, as `<staging root on MCP host>/<destination>/`, using the `destination` it chose when it enqueued;
  - set its config so that the MCP-host Staging folder is the same directory as slskd's `directories.downloads`, mounted on the MCP host;
  - list that directory locally to find the actual filenames, which covers files that were renamed by `exists: rename`.
- `GET /api/v0/options` could be used to read slskd's own downloads path for diagnostics or to detect a misconfiguration.
- The Files API (`/api/v0/files/downloads/directories[...]`) lists the downloads tree from slskd's side. Its directory and file names are base64-encoded in the URL, and deleting through it requires `remote_file_management: true`. ([FilesController.cs](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/src/slskd/Files/API/FilesController.cs), [docs/config.md § Remote File Management](https://github.com/slskd/slskd/blob/64773ef2c80cc2f098016f1f3570aa8760635f64/docs/config.md#remote-file-management)) This is not needed if the Staging folder is mounted on the MCP host.

## 6. Client libraries

| Library | Language | Status (as of 2026-12-01) | Notes |
|-|-|-|-|
| [bigoulours/slskd-python-api](https://github.com/bigoulours/slskd-python-api) ([PyPI `slskd-api`](https://pypi.org/project/slskd-api/)) | Python | 44 stars, last push 2026-08-30, latest release v0.2.4 (2026-04-10), [docs](https://slskd-api.readthedocs.io) | A thin wrapper. `transfers.enqueue(username, files)` uses the **obsolete per-user endpoint**, and it has **no batch or `destination` support** ([transfers.py#L93](https://github.com/bigoulours/slskd-python-api/blob/master/slskd_api/apis/transfers.py#L93)). Auth uses the `X-API-Key` header. |
| [gwenoleR/slskd-client](https://github.com/gwenoleR/slskd-client) ([npm `slskd-client`](https://www.npmjs.com/package/slskd-client)) | TypeScript | 2 stars, v1.0.1 published 2025-12-03, no activity since | It predates batches (0.26.0, July 2026). |
| [cratepilot/soulseek-toolkit](https://github.com/cratepilot/soulseek-toolkit) | TypeScript | 0 stars, last push 2026-07 | A "typed slskd client, candidate ranker, download orchestrator". Related prior art, but unproven. |
| [abl030/slskd-mcp](https://github.com/abl030/slskd-mcp), [mohsenil85/slskd-mcp](https://github.com/mohsenil85/slskd-mcp) | Python | 1–2 stars, inactive since Feb/Mar 2026 | Existing MCP servers for slskd. The first is an "AI-generated" one-to-one wrapper over all 93 operations. Neither covers the Release, tagging or Library workflow. |

**Conclusion:** no library is worth depending on. The workflow needs about 6 endpoints (search start, poll and responses; user directory; batch enqueue and poll; optional cancel), plus one header. A small typed HTTP client written for this project, in whichever language #1 settles on, is cheap and can use batches and `destination`, which no existing library supports.

## Open questions and caveats

- `uploadSpeed` units come from the peer's own report. Soulseek.NET documents it as bytes per second, but peers differ.
- `PUT /searches/{id}` is a cancel that keeps the results gathered so far. It could support "stop early once a good candidate appears". However, responses can't be seen until the search completes, so that would require cancelling blind once `responseCount` gets high enough.
- These facts come from reading the source, not from calling a running instance. One behaviour is worth checking on a real slskd before the spec is final: does `GET …/batches/{id}` include transfers that failed at enqueue time?
