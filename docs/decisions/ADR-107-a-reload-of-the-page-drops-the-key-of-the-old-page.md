---
type: adr
status: accepted
date: 2026-12-07
---

# ADR-107: A reload of the page drops the key of the old page

Status: accepted. Date: 2026-12-07.

## Context

The live mode of the Streamlit workspace ([ADR-105](ADR-105-streamlit-frontend.md)) sends the key of the visitor to
the API once, and the API keeps it in the vault of the process ([ADR-033](ADR-033-the-ephemeral-credential-vault.md)).
The handle of the key lives in the state of the Streamlit session, and the cookie of the API session lives in the
HTTP client that the same Streamlit session holds. Neither reaches the browser, by design.

A reload (F5) or a closed tab ends that arrangement without a word:

- the frontend of Streamlit 1.67 keeps the identifier of its session only in the memory of the page, so a reloaded
  page opens a new Streamlit session with an empty state;
- the new state builds a new HTTP client with an empty cookie jar, so the first call of the page issues a new API
  session;
- the server of Streamlit keeps the old session for two minutes in case the same page reconnects, and then drops it
  without calling any code of the application. Streamlit offers no public hook for the end of a session.

The old handle and the old cookie are gone, so nothing can call the "forget key" route or end the old API session.
Before this record the old key stayed in the vault until its time to live passed: one hour, or less when the API
session had less left.

```mermaid
sequenceDiagram
    participant B as Browser
    participant S as Streamlit server
    participant A as API and vault
    B->>S: open the page (Streamlit session 1)
    S->>A: POST /v1/sessions (cookie 1, held by S)
    S->>A: POST /v1/credentials (key, cookie 1)
    A-->>S: handle 1
    loop every minute while the page is open
        S->>A: POST /v1/credentials/heartbeat (handle 1)
    end
    B->>S: reload (Streamlit session 2, empty state)
    S->>A: POST /v1/sessions (cookie 2)
    Note over A: no beat for handle 1, so the vault drops it at the end of the idle time
```

## Options weighed

**A new key revokes the earlier keys of the same API session.** It does nothing for a reload, because the reloaded
page never reuses the old API session.

**The Streamlit side ends the old API session when its Streamlit session ends.** Streamlit has no public hook for
that moment. A finalizer on the state of the session depends on the garbage collector and on a private eviction
path. A `pagehide` beacon from the browser cannot authenticate, because the cookie lives in the Streamlit server and
not in the browser. Both would be guesses, and a key needs a bound that holds.

**An idle time for every credential, refreshed by its use.** It closes the gap with a bound that the server
enforces on its own: the sweeper wakes at the earliest deadline, so a vault that nobody touches still forgets. On its
own it would also drop the key of a visitor who reads an answer for longer than the idle time.

**The chosen shape: an idle time refreshed by a use and by a heartbeat of the open page.** The vault gives every
credential an idle deadline of five minutes (`DEFAULT_IDLE_SECONDS`), never later than its time to live. A run that
reads the key moves the deadline, and so does the new route `POST /v1/credentials/heartbeat`. The live view of the
workspace calls that route from a fragment that reruns every minute. The browser drives the timer of a fragment, so
the beats stop the moment the page is reloaded or closed.

## Decision

**A key whose page stopped beating dies at the end of its idle time, at most five minutes after the last beat or use,
and never later than its time to live.**

- The heartbeat answers `{"alive": true}` for a key of the session and `{"alive": false}` otherwise. A handle of
  another session gets the answer of a handle that never existed and keeps nothing alive (FR-006).
- The heartbeat never moves the time to live, so a credential still never outlives the session that holds it
  (FR-022).
- An expiry by idleness is an expiry: the run refuses the handle with the reason of an expired credential, and the
  page asks the visitor to connect the key again.
- A page that comes back after its key died learns it from the next beat and drops the handle.

Five minutes leaves room for four missed beats of an open page, which covers a network blip that Streamlit itself
recovers from in two minutes and a browser that slows the timers of a background tab. It cuts the life of an orphan key
from one hour to five minutes.

## Consequences

- A visitor who reloads or closes the page connects the key again. The disclosure next to the key field says so.
- A visitor who leaves the payments page for more than five minutes loses the key, because only that page beats.
- A client of the API that is not the workspace keeps its key alive by using it or by calling the heartbeat route.
- The heartbeat costs one small request per minute for each open page that holds a key.
- An active run keeps its own copy of the key until it ends, as before, so an idle expiry never stops a run.

## Links

- [ADR-033: the ephemeral credential vault](ADR-033-the-ephemeral-credential-vault.md)
- [ADR-040: the live mode on the origin of the backend](ADR-040-the-live-mode-on-the-origin-of-the-backend.md)
- [ADR-105: the Streamlit frontend](ADR-105-streamlit-frontend.md)
- The vault: [`ledgerlens/byok/vault.py`](../../ledgerlens/byok/vault.py)
- The heartbeat route: [`ledgerlens/api/byok.py`](../../ledgerlens/api/byok.py)
- The heartbeat of the page: [`app/interactive_views.py`](../../app/interactive_views.py)
