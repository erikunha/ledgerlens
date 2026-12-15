---
type: adr
status: accepted
date: 2026-11-21
---

# ADR-040: Credentialed requests to the demo API

## Context

The wired API serves Case Simulator and Live with a shared visitor session. The [Streamlit workspace](ADR-105-streamlit-frontend.md)
calls the API from its server process. A separate web client can also call the same API from the browser.

## Decision

### Streamlit portal

The Streamlit server reads `LEDGERLENS_API_BASE_URL`, which defaults to `http://127.0.0.1:8010`. It keeps one HTTP
client and cookie jar per Streamlit session. For Live, the portal accepts HTTPS or local loopback HTTP for the
API connection. The browser connects to Streamlit, so the portal's requests to the API do not require a CORS origin.

```mermaid
flowchart LR
  Browser[Browser] <-->|Streamlit connection| Portal[Streamlit server]
  Portal -->|HTTP requests with session cookie| API[Wired demo API]
  API -->|Session cookie, state and results| Portal
  Web[Separate browser client] <-->|Credentialed requests on an allowed origin| API
```

The portal creates a visitor session when an action needs one. On `401 SESSION_REQUIRED`, it clears the local
visitor state and surfaces the refusal. A later action can start a new session. See the
[workspace guide](../frontend.md) and [sandbox API](../api/sandbox.md) for setup and session behavior.

### Direct browser clients

Set `LEDGERLENS_CORS_ORIGINS` to a comma-separated list of exact origins on the API process. The wired application
installs CORS only when the list is nonempty and rejects wildcard origins. Use a credentialed request for the API
cookie, such as `credentials: "include"` for Fetch or `withCredentials: true` for EventSource. To send the
`SameSite=Lax` cookie across origins, publish the API and browser client on the same site with the same scheme.

| CORS setting | Value |
| --- | --- |
| Allowed methods | `GET`, `POST`, `DELETE`, `OPTIONS` |
| Allowed request headers | `Content-Type`, `Accept`, `X-LedgerLens-Schema-Version`, `Idempotency-Key`, `If-Match` |
| Exposed response headers | `X-LedgerLens-Schema-Version`, `X-LedgerLens-Key-Storage`, `X-LedgerLens-Key-Erasure`, `X-LedgerLens-Billing-Disclosure`, `X-LedgerLens-Branch-Hash`, `X-LedgerLens-Branch-State`, `Retry-After`, `Cache-Control`, `Pragma`, `Expires` |
| Preflight cache | 600 seconds |

### Session and live calls

`POST /v1/sessions` issues the signed `ledgerlens_session` cookie with `HttpOnly`, `SameSite=Lax` and `Path=/`.
The API uses the cookie to identify the session and checks resource ownership for private branches and runs.
The JSON session ID and the resource IDs do not grant access on their own.

Send the provider key in the body of `POST /v1/credentials`. Send the returned handle as `credential_handle` in
the body of `POST /v1/live-runs` or as `handle` in the body of `POST /v1/credentials/forget`. Keep keys and handles
out of URLs. `GET /v1/live-runs/{run_id}/events` publishes server-sent events from the API. In the portal, select
**Show run trace** to read those events.

With `LEDGERLENS_OFFLINE=1`, credential acceptance and the start of a live run return `503 LIVE_MODE_OFFLINE`.
The recorded views read published files and the sandbox remains available.

## Traceability

| Contract | Source |
| --- | --- |
| ADR-040, Streamlit transport, session recovery and HTTPS check | `app/interactive_views.py:96`, `app/interactive_views.py:122`, `app/interactive_views.py:147`, `app/interactive_views.py:440` |
| ADR-040, CORS settings and wiring | `ledgerlens/config.py:235`, `ledgerlens/api/cors.py:57`, `ledgerlens/api/cors.py:106`, `ledgerlens/api/cors.py:140`, `ledgerlens/api/wiring.py:224`, `tests/api/test_cors.py:91` |
| ADR-040, session authority and ownership | `ledgerlens/api/byok.py:569`, `ledgerlens/api/byok.py:921`, `ledgerlens/api/byok.py:1265`, `ledgerlens/api/sandbox.py:1003`, `ledgerlens/api/sandbox.py:1062` |
| ADR-040, credential handle and live events | `app/interactive_views.py:432`, `app/interactive_views.py:454`, `ledgerlens/api/byok.py:398`, `ledgerlens/api/byok.py:838` |
| ADR-040, offline mode and recordings | `app/interactive_views.py:508`, `ledgerlens/api/byok.py:1259`, `docs/decisions/ADR-105-streamlit-frontend.md:9` |
