# Local HTML media preview isolation

## Verified exposure

`GET /api/media/site/{token}/{path}` serves local HTML reports and their adjacent resources. Before this change, the HTML response had no CSP. Opening an untrusted HTML report could therefore execute its scripts on the authenticated `3721` origin and issue same-origin requests to the UI/API.

## Fix

- Site-root preview tokens now use 256 random bits and remain bounded by the existing in-memory LRU.
- Every preview response, including large-file `FileResponse` responses, sends a sandbox CSP. Scripts, network connections, form submission, and object embedding are blocked; same-origin passive resources and inline styles remain available for report layout.
- `nosniff` and `no-store` are applied to all preview assets.

The preview is intentionally static: scripts embedded in HTML reports no longer run. This avoids granting uploaded report content the `3721` application’s scripting privileges.

## Regression coverage

`tests/test_macos_and_bugfixes.py` checks token entropy and asserts the preview response carries `sandbox`, `script-src 'none'`, `connect-src 'none'`, `nosniff`, and `no-store`.
