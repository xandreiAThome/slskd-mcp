# Discogs API: proving a Release exists elsewhere

Research for issue #5. Question: can the Discogs API cheaply confirm that a Track or Release exists when MusicBrainz or Soulseek doesn't have it?

Researched 2026-12-01. The live calls were unauthenticated and sent a generic User-Agent.

## Answer

**Yes. It takes one search call, but it needs a personal access token.**

- **Cost:** one `GET /database/search` per check, filtered by artist and release title (or by track title).
- **Auth:** the search endpoint is documented as requiring auth. As of 1 December 2026, Discogs rejects *all* unauthenticated API calls with `401`. So each user puts their own personal access token in **config**. Without one, the Discogs check is skipped.
- **Rate limit:** 60 requests per minute with auth, which is plenty for an on-demand, client-driven check.
- **What a hit gives us:** the Discogs URL, year, country, formats, labels, catalogue number and master ID.
- **MusicBrainz import:** a Discogs **release** URL (not a master URL) is what MusicBrainz's import tools accept. Those are the Discogs importer userscript and Harmony.
- **Terms of use:** fine for a personal or open-source tool, with these obligations:
  - Show attribution ("Data provided by Discogs" plus a link) next to the data.
  - Put a non-affiliation notice in the docs.
  - Don't cache results longer than needed.
  - Don't ship a shared key.

## 1. Search endpoints

`GET https://api.discogs.com/database/search` takes these parameters: `q, type, title, release_title, credit, artist, anv, label, genre, style, country, year, format, catno, barcode, track, submitter, contributor, sort, sort_order`. `type` is one of `release | master | artist | label`. The docs say: "Authentication (as any user) is required." ([API docs: Search](https://www.discogs.com/developers/#page:database,header:database-search), [archived 2026-11-06](https://web.archive.org/web/20261106175637/https://www.discogs.com/developers/))

How the parameters map to our vocabulary:

- **Release check:** `type=master&artist=…&release_title=…`.
  - A Discogs *master* is roughly a MusicBrainz **Release group**.
  - One master hit is enough to say "this album exists".
  - Fall back to `type=release` for things with no master, such as many singles and small-label releases.
- **Track check:** `artist=…&track=…` searches tracklists. It returns releases or masters that contain the track, because Discogs has no standalone track entity.
  - In our live test, `artist=Radiohead&track=Paranoid Android&type=master` returned 40 masters. They included bootlegs and live videos.
  - So filter out results whose `format` contains `"Unofficial Release"`, and rank results by title match.
- **Pagination:** use `per_page` (the default is 50). One page with `per_page=5` is enough for an existence check.

Live check on 2026-12-01: `type=release&artist=Radiohead&release_title=OK Computer` returned 252 items, all under `master_id: 21491`.

## 2. Auth, rate limits, User-Agent

### Auth

The auth options are compared in a table in the [Authentication docs](https://web.archive.org/web/20261106175637/https://www.discogs.com/developers/):

| Credentials | Rate tier | Image URLs | Acts as a user |
|---|---|---|---|
| None | Low (25 per minute) | No | No |
| Consumer key + secret | High (60 per minute) | Yes | No |
| Personal access token | High | Yes | Token holder only |

To send credentials, use either the header `Authorization: Discogs token=…` or the `?token=` query parameter. The header is better because it keeps the token out of logs.

**Unauthenticated access ends.** The forum announcement ["API Update: Unauthenticated API calls will no longer work after Dec 1"](https://www.discogs.com/forum/thread/1189875) ([archived](https://web.archive.org/web/20261117100353/https://www.discogs.com/forum/thread/1189875)) says that after 1 December:

- requests without credentials "will be rejected with a 401 Unauthorized error";
- apps must authenticate "via personal access token or OAuth".

On 2026-12-01 at about 06:00 UTC, our unauthenticated calls to `/database/search`, `/releases/{id}` and `/masters/{id}` still returned `200` with `X-Discogs-Ratelimit: 25`. The cutover hadn't happened yet when we tested. **Plan as if it has.**

Personal access tokens are generated in [Discogs developer settings](https://www.discogs.com/settings/developers). That page needs a free Discogs account.

### Rate limits

- **Limits:** "Authenticated requests are limited to 60 per minute, and unauthenticated requests are limited to 25 per minute." The limit is a moving average over a 60-second window.
- **Headers:** every response carries `X-Discogs-Ratelimit`, `-Used` and `-Remaining`. Going over the limit returns `429`.
- **Source:** [Rate Limiting](https://www.discogs.com/developers/#page:home,header:home-rate-limiting).

### User-Agent

The User-Agent is mandatory and must be unique, preferably in RFC 1945 form. The docs' example is `LibraryMetadataEnhancer/0.3 +http://example.com/lime`.

A missing User-Agent gives empty responses ([General Information / FAQ](https://www.discogs.com/developers/#page:home,header:home-general-information)).

Suggested value: `slskd-mcp/<version> +https://github.com/xandreiAThome/slskd-mcp`.

## 3. Terms of use for a personal or open-source tool

Source: [API Terms of Use](https://support.discogs.com/hc/articles/360009334593-API-Terms-of-Use), last updated 27 May 2025 ([archived](https://web.archive.org/web/20251118015920/https://support.discogs.com/hc/en-us/articles/360009334593-API-Terms-of-Use)).

- **Our data is CC0.** CC0 covers release titles, dates, format, track listings, barcodes and identifiers, credits, versions, and artist and label names.
- **Images and marketplace data are restricted.** That includes prices, `lowest_price` and `num_for_sale`. Don't report them.
- **Required notices:**
  - In our README or docs: "This application uses Discogs' API but is not affiliated with, sponsored or endorsed by Discogs. 'Discogs' is a trademark of Zink Media, LLC."
  - Next to any Discogs data: "Data provided by Discogs", hyperlinked (no `nofollow`) to the discogs.com page holding the data. Our tool output already includes that URL, so this is a one-line label.
- **Freshness and caching:**
  - Don't display Content that is more than 6 hours older than what the site shows.
  - Don't "cache or store the Content longer than is necessary to provide a service".
  - So a saved Flag or Unavailable should keep only the Discogs **ID and URL**, and re-fetch details when they're listed.
- **Keys:** don't create extra keys to get around rate limits, and don't give API access to third parties. When the tool is open-sourced, **each user supplies their own token**. Never bundle a key in the code.
- **Commercial use:** allowed in general. A free, open-source personal tool is clearly fine.
- **Data dumps:** the CC0 monthly data dumps are an offline alternative, but far too heavy for this use.

## 4. What a hit returns that's worth reporting

These are the fields of a search result (observed live, and they match the docs):

`id, type (release|master), title ("Artist - Title"), year, country, format[], formats[], label[], catno, barcode[], genre[], style[], master_id, master_url, resource_url, uri, community, thumb, cover_image`

- **`uri`** is relative, for example `/release/1859740-Radiohead-OK-Computer`. Prefix it with `https://www.discogs.com`. The MusicBrainz-canonical form drops the slug: `https://www.discogs.com/release/1859740` (see §5).
- **`thumb` and `cover_image`** come back empty without auth. With auth they are Restricted Data (images), so don't use them.
- **Worth reporting:**
  - type and canonical URL;
  - title;
  - year and country;
  - formats (for example `CD, Album, Reissue`);
  - first label and `catno`;
  - `master_id` (which groups the editions).
- **`GET /releases/{id}`** adds `tracklist` (positions, titles, durations), `labels`, `identifiers` and `data_quality`. It costs one more call. Fetch it only if the user wants to compare track lists.
- **`GET /masters/{id}`** gives `main_release`. That is a sensible release to point MusicBrainz import at when we only have a master.

## 5. Does the URL work with MusicBrainz's import-from-Discogs flow?

**Yes, for release URLs.**

### The Discogs importer userscript

[murdos/musicbrainz-userscripts `discogs_importer.user.js`](https://github.com/murdos/musicbrainz-userscripts/blob/master/discogs_importer.user.js) runs on `https://www.discogs.com/*`.

- On a **release** page:
  - it calls `https://api.discogs.com/releases/{id}`;
  - it builds a form that POSTs to `https://musicbrainz.org/release/add`, which is [release editor seeding](https://wiki.musicbrainz.org/Development/Release_Editor_Seeding);
  - it seeds a Discogs URL relationship (`link_type` 76).
- On a **master** page it only adds links to the matching MusicBrainz entities. It shows no import button.
- **So point the user at a release URL.**
- **Risk:** the script fetches the Discogs API from the browser without credentials. After the 1 December change, that may break until the script's maintainers adapt it. Its latest version is `2026.11.30.1`, and no auth change was visible.

### Harmony

[Harmony](https://github.com/kellnerd/harmony) has a Discogs provider ([`providers/Discogs/mod.ts`](https://github.com/kellnerd/harmony/blob/main/providers/Discogs/mod.ts)).

- **URLs it accepts:** `www.discogs.com/{release|master|artist|label}/{id}` with an optional slug.
- **Lookups:** releases are looked up by ID. Barcode (GTIN) lookup is also supported.
- **Auth:** the server operator's key and secret are used when configured.
- **Seeding:** Harmony seeds the MusicBrainz release editor.
- **For our tool:** a Discogs release URL can be handed to Harmony as an import source.

### Canonical URL form

MusicBrainz's `URLCleanup.js` ([source](https://github.com/metabrainz/musicbrainz-server/blob/master/root/static/scripts/edit/URLCleanup.js)) rewrites any Discogs URL to `https://www.discogs.com/{release|master|artist|label}/{id}`. It strips the slug and locale, and turns `master/view/N` into `master/N`.

### Checking whether MusicBrainz already links it

Before Flagging, check the [MusicBrainz web service](https://musicbrainz.org/doc/MusicBrainz_API) to see whether MusicBrainz already links that Discogs URL:

`GET https://musicbrainz.org/ws/2/url?resource=https://www.discogs.com/release/{id}&inc=release-rels&fmt=json`

- For masters, use `inc=release-group-rels`.
- A `404` means no MusicBrainz entity links that URL.
- Live examples:
  - `release/249504` resolves to MusicBrainz release `dc919562-…`;
  - `master/21491` resolves to a release-group relation;
  - `release/4950798` returns `404`.
- A `404` doesn't prove the Release is missing from MusicBrainz, because the link might just not have been added. But a hit proves it is there.

## Implications for slskd-mcp

- **Config:** add an optional `discogs.token`. If it is absent, the Discogs check is off and the tool says so.
- **Flow, when MusicBrainz has no Release:**
  1. Search Discogs, masters first and then releases.
  2. On a hit, raise a **Flag** ("missing from MusicBrainz; exists on Discogs: <release URL>"). Pick `main_release` if only a master hit.
  3. Run the MusicBrainz URL lookup first to catch the case where the Release is only unlinked.
- **Flow, when Soulseek has nothing:** the outcome is **Unavailable**. A Discogs URL can be attached as evidence that the release is real.
- **Storage:** keep only the Discogs ID and URL in saved Flags and Unavailables, to respect the caching clause.
- **Output:** label Discogs-derived fields "Data provided by Discogs" with the link.
- **Model:** use the Release group ↔ master and Release ↔ release mapping.
