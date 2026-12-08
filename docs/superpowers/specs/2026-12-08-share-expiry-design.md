# Share: open links that expire, lighter videos, per-IP limit — design

Date: 2026-12-08. Builds on the share phases 1-4 (`docs/superpowers/specs/2026-12-07-share-with-friends-design.md`, runbook `docs/SHARING.md`).

## Intent

The owner sends **one link per publication** to a group (not one link per person). The link must stop working by itself after a chosen time (default one day), for everybody, without the owner having to remember to remove it. A leaked link must do limited damage. Separately, the first real publication showed that a 2.5 h drive weighs 7.1 GB for one camera at 720p (CRF 26 averages ~6.3 Mbps on road footage), so the R2 free tier (10 GB) holds about one drive; the videos must get lighter.

## Goals

- `adicionar ID --aberta [--valido 12h|1d|3d|sempre]`: open entries get an expiry, **default 1 day**; `sempre` = no expiry.
- After the expiry the Worker answers **410** for the entry document and its videos (the page shows the existing "Este link não está mais disponível" landing; a direct video URL stops too). Browser caches of open objects never outlive the expiry.
- `alterar ID --valido X` extends/shortens without changing the link; changing visibility keeps the current behaviour (new `share_id`, old link dies).
- `publicar` deletes the objects of expired entries (the entry stays in the manifest, `listar` shows it as expired, `alterar --valido` revives it with the same link).
- `listar`/`adicionar`/`alterar` show the expiry in local time and the full link when `config.json` is valid.
- Transcode with a bitrate ceiling so road footage lands near 2.5 Mbps.
- A Cloudflare rate-limiting rule per IP on the share hostname (owner's zone, configured by the controller through the API and documented generically).

## Non-goals / anti-goals

- No visitor counter ("block after 20 people"): without login a person is not identifiable (CGNAT shares IPs; a private tab resets cookies) and counting needs new state (Durable Object/KV). Rejected in conversation with the owner; expiry + regenerate + rate limit cover the leak case.
- No expiry for private entries (login already controls who sees them).
- The local preview (`visualizar`) does not enforce expiry (intentional twin difference, documented).

## Approaches considered

1. **Expiry as R2 object metadata on the entry document, checked by the Worker (chosen).** `publicar` uploads `a/<sid>.json` with `x-amz-meta-expires-at` (measured live: rclone 1.60 `--header-upload "X-Amz-Meta-Expires-At: …"` lands in R2 metadata `expires-at`). Every `/a/` request HEADs `a/<sid>.json` and refuses when expired. Extending only re-uploads the small JSON (the document body carries `expires_at`, so its digest changes); videos are untouched.
2. Metadata on every object: extending the link would re-upload gigabytes of video. Rejected.
3. Only `publicar` deletes expired objects (no Worker check): expiry would depend on the owner running a command at the right time. Rejected.

## Decisions

- `expires_at`: UTC string `YYYY-MM-DDTHH:MM:SSZ`, computed at `adicionar`/`alterar` time as now + duration; only on `visibility: open`; optional (old manifests = no expiry). Durations: `^([1-9][0-9]{0,2})([hd])$` or `sempre`.
- Worker: a stored `expires-at` that does not match that exact format counts as expired (fail closed); a missing `a/<sid>.json` makes the videos 404; open-object `Cache-Control` becomes `public, max-age=min(300, seconds left)` (no-store when ≤ 0 is moot: it is 410 then).
- 410 body `Este link expirou.`, `Cache-Control: no-store`.
- `conferir`: published open keys of entries already expired must answer 410 (or 404); others as today.
- Transcode: `-maxrate 2500k -bufsize 5000k` on top of CRF; `TRANSCODE_VERSION` 3 (cache re-keys, the published drive is re-encoded on the next `publicar`).
- Rate limit (Cloudflare, not in the repo): host = share hostname, per IP (+ colo), 10 s period, block 10 s when > 150 requests (video Range traffic stays far below); free plan allows one such rule.
