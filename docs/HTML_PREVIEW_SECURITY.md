# Local HTML media preview isolation

## Verified exposure

`GET /api/media/site/{token}/{path}` serves local HTML reports and their adjacent resources. Before this change, the HTML response had no CSP. Opening an untrusted HTML report could therefore execute its scripts on the authenticated `3721` origin and issue same-origin requests to the UI/API.

## Fix (Plan B: isolated `null`-origin interactive sandbox)

- Site-root preview tokens now use 256 random bits and remain bounded by the existing in-memory LRU.
- Every preview response, including large-file `FileResponse` responses, sends `Content-Security-Policy: sandbox allow-scripts; ...` **without `allow-same-origin`** (and the preview `<iframe>` also enforces `sandbox="allow-scripts"`).
- Local HTML report sliders, charts, and interactive scripts continue to work inside an isolated opaque (`null`) origin, while same-origin access to `3721` APIs, cookies, `localStorage`, parent DOM, network connections (`connect-src 'none'`), form submissions (`form-action 'none'`), and object embeds (`object-src 'none'`) are completely blocked.
- `nosniff` and `no-store` are applied to all preview assets.
- **Public Relay (`zhongling/relay.py`) parity & multi-file support**:
  - `_RELAY_PASSTHROUGH_HEADERS` forwards `Content-Security-Policy` and `X-Content-Type-Options`, and `_ensure_site_preview_headers` enforces the isolated `sandbox allow-scripts` (never `allow-same-origin`) CSP on all `/api/media/site/*` and `/api/media/site-cap/*` responses (closing the new-tab bypass on remote relays).
  - Because `null`-origin sandboxed documents strip `SameSite=Lax` relay cookies on relative subresource requests (`css/`, `js/`, `data/`), the relay rewrites `site_url` returned by authenticated `GET /api/media/inspect` into a short-lived (2h), `GET/HEAD`-only HMAC capability path `/api/media/site-cap/{cap}/{site_token}/{rel_path}` bound to `node_id + site_token + password_updated_at`. Changing the node access password revokes all outstanding preview capability URLs immediately.

## Regression coverage

`tests/test_macos_and_bugfixes.py` checks token entropy and asserts the preview response carries `sandbox allow-scripts` (without `allow-same-origin`), `connect-src 'none'`, `form-action 'none'`, `object-src 'none'`, `nosniff`, and `no-store`.
`tests/test_relay_html_preview.py` covers relay CSP passthrough/enforcement, `site-cap` signing/verification/revocation, directory binding, method restrictions, and unauthenticated subresource loading inside an isolated `null`-origin sandbox.
