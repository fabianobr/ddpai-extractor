# Share trips with friends — design

Status: approaches and main decisions chosen by the project owner on 2026-12-07; document pending
approval.

## Why

The trip studio (`web/index.html`) only runs on the owner's machine (`./run.sh`, bound to
`127.0.0.1`). The owner wants to show **chosen** trips to friends over the internet, keeping control
over who sees what, without exposing the rest of the archive, and with the videos hosted outside the
home machine.

## Goals

- The owner picks which index entries (`trip` / `stop` / `video`) are shared and, for each, which
  cameras.
- Each shared entry is either **open** (anyone with its link, no login) or **private** (only invited
  friends, after login). The owner decides per entry and can change it or withdraw it.
- Login for private entries: an allowlist of e-mails managed by the owner; a friend signs in with a
  one-time code sent by e-mail **or** with Google.
- Shared pages keep the studio's core: video, map and timeline linked (seek, play, chapters).
- Videos are hosted outside the home machine and play in any modern browser.
- Publishing and withdrawing are commands run from the owner's machine.

## Non-goals (v1)

- Privacy zones (automatic cut of the route around home/work): the owner controls exposure by
  choosing open vs private per entry. Trimming a shared entry to a time range is a possible follow-up.
- Blurring plates/faces.
- Serving the original HEVC files or their audio.
- Friends uploading, commenting or editing anything.
- Publishing through the GitHub CI.

## Anti-goals (failure even if it "works")

- Any private entry (its JSON, its videos, or its presence in a list) reachable without a valid
  login, by any path: the public hostname, a `*.workers.dev` / preview alias, a guessed id, a cache.
- An open entry discoverable without its link (listed publicly, guessable id, indexed by search
  engines).
- Personal data in the public repo: trip JSON, videos, coordinates, places, the real hostname, the
  Cloudflare account id, the Access audience tag, the allowlist of e-mails.
- Audio or full-resolution originals uploaded.

## Constraints

- Repo is public; generated and local files live under `working_data/` (gitignored).
- Python standard library only for the repo's Python code; external binaries are acceptable
  (ffmpeg already is). The frontend stays plain HTML/JS with no build step.
- Current merged videos: HEVC 1080p with AAC audio, ~237 GB in total; HEVC does not play everywhere.
- The owner's domain is already on Cloudflare (Tunnel + Access in use for other subdomains;
  `wrangler` already used for a Worker in another repo). This document uses `viagens.example.com`
  as the hostname placeholder.
- Cloudflare free tiers: Access up to 50 users; R2 10 GB storage free, then about US$ 0.015/GB-month,
  no egress fees.

## Approaches

1. **Cloudflare: Worker with static assets + R2 + Access (chosen).** The app shell is static; data
   and videos sit in a private R2 bucket served by the Worker; Cloudflare Access gates the private
   path. Keeps video/map sync (the page controls a plain `<video>`), one hostname, one login, no
   egress cost. Needs transcoding and a one-time Cloudflare setup.
2. **Videos on Google Drive, page protected elsewhere.** Rejected: Drive has no stable direct video
   URL a `<video>` element can stream (large files hit the virus-scan interstitial, download quotas,
   and a link only works if the file is public to anyone with it). Embedding Drive's player loses the
   video/map sync; private sharing needs a Google account and per-file grants for every friend.
3. **Keep serving from home through Cloudflare Tunnel + Access.** Rejected: the owner wants the videos
   hosted outside, and it would require the home machine to be on.

The design uses a **Worker with static assets** instead of Cloudflare Pages (the plan presented in
conversation said Pages): a Worker can turn off its `workers.dev` and preview URLs, so the only way
in is the custom hostname covered by Access, and the same code serves R2 with Range support.

## Design

```mermaid
flowchart LR
    subgraph local["Owner's machine (working_data/share/, gitignored)"]
        IDX[data/trips.json] --> CLI["share CLI: choose entries, cameras, open/private"]
        MV[merged_videos/*.mp4] --> TX["transcode: H.264 720p, no audio, faststart"]
        CLI --> M[manifest.json]
        M --> X[export: sanitized JSON per entry + private index]
        M --> TX
        X --> ST[staging/]
        TX --> ST
        ST -->|rclone sync| R2
        WEB[web/ + share config] -->|wrangler deploy| W
    end
    subgraph cf["Cloudflare"]
        W["Worker viagens.example.com (static shell)"]
        R2[("R2 bucket: a/ and p/")]
        ACC{"Access app: /p/*\nallow: e-mail list\nlogin: e-mail code + Google"}
        W --> R2
    end
    F1[Anyone with an open link] -->|"/#a-ID → /a/ID.json, /a/v/…"| W
    F2[Invited friend] --> ACC -->|"/#p-ID, /p/index.json, /p/v/…"| W
```

### Visibility model and URLs

- Every shared entry gets a **share id**: 128 random bits, base64url (e.g. 22 chars). It replaces
  the trip id everywhere in published data and file names (no date, no original id in URLs or keys).
- Open entry: link `https://viagens.example.com/#a-<sid>`; data `/a/<sid>.json`; videos
  `/a/v/<sid>_front.mp4`, `/a/v/<sid>_rear.mp4`. Not listed anywhere public.
- Private entry: link `https://viagens.example.com/#p-<sid>`; data `/p/<sid>.json`; videos
  `/p/v/<sid>_<camera>.mp4`.
- `/p/index.json` (private, login required) lists **all** shared entries (open and private) with the
  summary fields the trip picker needs and each entry's data URL, so a logged-in friend browses
  everything shared.
- Changing an entry's visibility moves its objects to the other prefix **under a new share id** (the
  old link stops working). Withdrawing deletes its objects. Visibility changes take effect on the
  next publish.

### Local side: `src/sharing/` (Python, stdlib)

- `share` CLI in Portuguese, consistent with `trip_import` (e.g. `python3 -m src.sharing.share
  listar | adicionar ID --visibilidade aberta|privada --cameras dianteira,traseira | alterar |
  remover | publicar [--simular] | estado`). Exact command names are the builder's call.
- `manifest.json` in `working_data/share/`: per entry `trip_id`, `share_id`, `visibility`,
  `cameras`, optional `title`; plus publish state (uploaded object keys and content hashes) so a
  publish only uploads what changed and deletes what was removed.
- `working_data/share/config.json` (local only): hostname, R2 bucket and rclone remote name, Access
  team domain and audience tag. Never committed; the CLI explains what is missing.
- **Sanitized export**: an allowlist of fields the frontend needs (builder derives it from what
  `web/` reads); drops `video_notes`, file names and original paths, the original `id`; video paths
  rewritten to the `/a/v/…` or `/p/v/…` URLs. Entries without a chosen camera get that camera `null`
  (the UI's single-camera mode already exists) and `video_status` adjusted.
- **Transcode** each chosen camera with ffmpeg: libx264, height 720 (`scale=-2:720`), CRF and preset
  reusing the constants in `build_database.py`, `-pix_fmt yuv420p`, `-an` (audio always removed),
  `-movflags +faststart`. Cached by source file + settings so re-publishing does not re-encode.
  Duration must match the source so `video_sync` stays valid.
- Before uploading, `publicar` prints what will be added/changed/removed per visibility and the total
  size vs the R2 free tier, and asks for confirmation.
- **Upload** with `rclone` (S3-compatible R2 remote, multipart for multi-GB files): a documented
  external dependency like ffmpeg. *Builder's call:* replacing it with a stdlib S3 SigV4 client is
  acceptable if it stays small and tested.

### Cloudflare side: `deploy/share-worker/`

- Worker (JS module) with static assets = the app shell (`web/` files + a generated share config).
  `workers_dev = false`, preview URLs off, route only on the custom hostname. `wrangler.toml` in the
  repo uses placeholders; real hostname, account id, Access team domain and audience come from env /
  local config at deploy time (same convention as the owner's other Worker).
- Routes:
  - `GET /a/<sid>.json`, `GET /a/v/<sid>_<camera>.mp4` → R2 key `a/…`, no auth.
  - `GET /p/…` → **verify the `Cf-Access-Jwt-Assertion` JWT** (signature against the team's
    `/cdn-cgi/access/certs`, `aud`, `exp`) before reading R2 key `p/…`; otherwise 403. This is
    defense in depth: a missing or mis-scoped Access app must not expose private data.
  - `GET /p/entrar` → after Access login, redirect to `/`.
  - Anything else not a static asset → 404. No directory listing.
- Videos: honor `Range` (single range) with `206`, `Content-Range`, `Accept-Ranges: bytes`;
  `HEAD` support.
- Headers on every response: `Content-Security-Policy` (scripts from self and the pinned Leaflet
  URL with SRI, no `unsafe-inline` for scripts — the builder chooses between hashing the inline
  scripts at deploy or moving them to files in the shell; `img-src` allows OSM tiles; `media-src
  'self'`; `frame-ancestors 'none'`), `X-Robots-Tag: noindex, nofollow`, `Referrer-Policy:
  no-referrer`, `X-Content-Type-Options: nosniff`, `Strict-Transport-Security`,
  `Permissions-Policy` denying unused features. Private responses `Cache-Control: private`; never
  cached in a shared cache.
- `robots.txt` disallowing everything.

### Access configuration (one-time, documented runbook)

- One self-hosted Access application for `viagens.example.com/p/*`.
- Policy *Allow*: the owner's list of e-mails (editable in the Zero Trust dashboard; adding/removing a
  friend needs no deploy).
- Login methods: One-time PIN (e-mail code) and Google (configure the Google identity provider in
  Zero Trust if not yet present). Session duration: 7 days (owner can change it).
- The rest of the hostname is not behind Access (the shell holds no data).

### Frontend: share mode in `web/`

- A config file present only in the published shell (e.g. `share-config.js`) switches the page to
  share mode; without it the page behaves exactly as today (local `../data/trips.json`).
- Share mode:
  - `#a-<sid>` → load `/a/<sid>.json`, show that entry; the trip picker shows only it.
  - `#p-<sid>` or no hash → load `/p/index.json`. If not logged in (fetch blocked or redirected),
    show a short landing: "Viagens compartilhadas — entrar" linking to `/p/entrar`; for `#p-<sid>`
    the link returns to that entry after login.
  - Hash format and `replaceState` sync follow the existing `#viagem-<id>` behaviour.
  - Hide local-only UI: file names / notes in the details panel, the import empty state and its
    command.
  - Missing optional fields from the sanitized JSON must not break rendering.
- Pure logic (hash parsing, data URL resolution, landing decision) lives in a testable module next to
  `trip-model.js`.

### Testing

- Python unittest: manifest operations, share id format/uniqueness, sanitized export (field
  allowlist, no original id/paths, video URL rewrite, camera omission), visibility change producing a
  new id, publish plan (add/change/remove) from manifest + state, ffmpeg command line (mocked), and a
  **leak test**: an export with mixed entries never writes a private entry under `a/` or into
  anything outside `p/`.
- Node (`node --test`, no npm deps): Worker routing, Range parsing/responses, JWT verification with a
  test key (valid, wrong `aud`, expired, missing), headers present on every route; frontend share-mode
  helpers.
- Manual checklist (`tests/` or the runbook): anonymous browser gets 403/login for `/p/index.json`,
  `/p/<sid>.json` and a `/p/v/` video; `*.workers.dev` unreachable; open link plays and seeks; a
  removed friend is refused after their session ends; withdrawn entry returns 404; response headers
  present.

### Delivery (one PR per phase, from `develop`, TDD)

1. `src/sharing/`: manifest, sanitized export, transcode, staging layout, publish plan (no network).
2. Frontend share mode.
3. `deploy/share-worker/`: Worker, headers, Range, JWT check, `wrangler.toml` template, tests.
4. Publish (`rclone` sync + `wrangler deploy`), runbook `docs/SHARING.md` (setup of R2, rclone remote,
   Worker custom domain, Access app and login methods; operating: invite/remove friend, publish,
   withdraw), manual verification.

## Left to the builder

- CLI command and option names; exact JSON field allowlist (derived from `web/`); inline-script
  handling for CSP; cache keys for transcodes; layout of the share config file; rclone vs a stdlib S3
  client (see above).
