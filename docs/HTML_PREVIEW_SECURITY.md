# Local HTML media preview isolation

## Verified exposure

`GET /api/media/site/{token}/{path}` serves local HTML reports and their adjacent resources. Before this change, the HTML response had no CSP. Opening an untrusted HTML report could therefore execute its scripts on the authenticated `3721` origin and issue same-origin requests to the UI/API.

## Fix (Plan B: isolated `null`-origin interactive sandbox)

- Site-root preview tokens now use 256 random bits and remain bounded by the existing in-memory LRU.
- Every preview response, including large-file `FileResponse` responses, sends `Content-Security-Policy: sandbox allow-scripts; ...` **without `allow-same-origin`** (and the preview `<iframe>` also enforces `sandbox="allow-scripts"`).
- Local HTML report sliders, charts, and interactive scripts continue to work inside an isolated opaque (`null`) origin, while same-origin access to `3721` APIs, cookies, `localStorage`, parent DOM, network connections (`connect-src 'none'`), form submissions (`form-action 'none'`), and object embeds (`object-src 'none'`) are completely blocked.
- `nosniff` and `no-store` are applied to all preview assets.

## Regression coverage

`tests/test_macos_and_bugfixes.py` checks token entropy and asserts the preview response carries `sandbox allow-scripts` (without `allow-same-origin`), `connect-src 'none'`, `form-action 'none'`, `object-src 'none'`, `nosniff`, and `no-store`.
