"""Send opt-in operational counts for the public demo and review to its LangSmith project."""

import re
import sys
from datetime import UTC, date, datetime, timedelta
from functools import partial
from http import HTTPStatus
from os import getenv
from threading import Lock, Thread
from time import monotonic, sleep
from uuid import uuid4

import httpx

_PROJECT_ENV = "LEDGERLENS_TRACE_PROJECT"
_KEY_ENV = "LEDGERLENS_TRACE_KEY"
_PROJECT_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_RUNS_URL = "https://api.smith.langchain.com/api/v1/runs"
_RUN_ID = "id"
_API_KEY_HEADER = "x-api-key"
_REVIEW_RUN = "ledgerlens-public-review"
_DEMO_RUN = "ledgerlens-public-demo"
_CHECK_RUN = "ledgerlens-public-demo-check"
_CHECK_ARGS = ["--check"]
_INGEST_ARGS = ["--check-ingest"]
_TIMEOUT_SECONDS = 1.0
_INGEST_WAIT_SECONDS = 2.0
_MIN_INTERVAL_SECONDS = 60
_MAX_ATTEMPTS_PER_DAY = 50


class _AttemptLimit:
    """Share a quota across Streamlit sessions in this process."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._day = date.min
        self._attempts = 0
        self._last_attempt = float("-inf")

    def reserve(self, day: date) -> bool:
        with self._lock:
            now = monotonic()
            if day < self._day or now - self._last_attempt < _MIN_INTERVAL_SECONDS:
                return False
            if day > self._day:
                self._day = day
                self._attempts = 0
            if self._attempts >= _MAX_ATTEMPTS_PER_DAY:
                return False
            # Keep failed requests in the budget so an outage cannot trigger extra attempts.
            self._last_attempt = now
            self._attempts += 1
            return True


_limit = _AttemptLimit()
_sending = Lock()


def _configuration() -> tuple[str, str] | None:
    project = getenv(_PROJECT_ENV, "")
    key = getenv(_KEY_ENV, "").strip()
    if not key or not _PROJECT_SLUG.fullmatch(project):
        return None
    return project, key


def _client(key: str) -> httpx.Client:
    return httpx.Client(
        headers={_API_KEY_HEADER: key}, timeout=_TIMEOUT_SECONDS, trust_env=False, follow_redirects=False
    )


def _submit(
    project: str, key: str, name: str, *, duration_ms: int, **metrics: int | bool
) -> str | None:
    end = datetime.now(UTC)
    if not _limit.reserve(end.date()):
        return None
    run_id = str(uuid4())
    payload = {
        _RUN_ID: run_id,
        "name": name,
        "session_name": project,
        "run_type": "chain",
        "inputs": {},
        "start_time": (end - timedelta(milliseconds=duration_ms)).isoformat(),
        "end_time": end.isoformat(),
        "extra": {"metadata": {"duration_ms": duration_ms, **metrics}},
    }
    # The ingest endpoint returns 202 before storage. Its response body cannot verify the run.
    with _client(key) as client, client.stream("POST", _RUNS_URL, json=payload) as response:
        return run_id if response.status_code == HTTPStatus.ACCEPTED else None


def record_investigation(*, succeeded: bool, duration_ms: int, span_count: int, tool_count: int) -> None:
    """Attempt one completed run with primitive metrics and no investigation content."""
    config = _configuration()
    if config is None or type(succeeded) is not bool:
        return
    if any(type(value) is not int or value < 0 for value in (duration_ms, span_count, tool_count)):
        return
    try:
        _submit(
            *config,
            _DEMO_RUN,
            succeeded=succeeded,
            duration_ms=duration_ms,
            span_count=span_count,
            tool_count=tool_count,
        )
    except Exception:
        # A telemetry failure cannot affect the answer or propagate provider details into the app.
        return


def queue_investigation(*, succeeded: bool, duration_ms: int, span_count: int, tool_count: int) -> None:
    """Queue the public investigation without holding up the answer."""
    _queue(partial(
        record_investigation, succeeded=succeeded, duration_ms=duration_ms, span_count=span_count, tool_count=tool_count
    ))


def queue_review(*, succeeded: bool, duration_ms: int, event_count: int, waiting_for_review: bool) -> None:
    """Send only operational counts and print the random receipt after acceptance."""
    if type(succeeded) is not bool or type(waiting_for_review) is not bool:
        return
    if any(type(value) is not int or value < 0 for value in (duration_ms, event_count)):
        return

    def submit():
        config = _configuration()
        if config is None:
            return
        receipt = _submit(
            *config, _REVIEW_RUN, succeeded=succeeded, duration_ms=duration_ms,
            event_count=event_count, waiting_for_review=waiting_for_review,
        )
        if receipt:
            print(receipt, flush=True)

    _queue(submit)


def _queue(report):
    """Drop overlapping reports across both public workflows."""
    if not _configuration() or not _sending.acquire(blocking=False):
        return

    def send() -> None:
        try:
            report()
        except Exception:
            # Provider errors can contain sensitive details.
            pass
        finally:
            _sending.release()

    try:
        Thread(target=send, name="ledgerlens-metrics", daemon=True).start()
    except Exception:
        _sending.release()


def main(args: list[str] | None = None) -> int:
    """Submit a synthetic run and verify it by ID when the key allows reads."""
    args = sys.argv[1:] if args is None else args
    if args not in (_CHECK_ARGS, _INGEST_ARGS):
        print("Usage: python -m ledgerlens.observability.public_trace [--check | --check-ingest]", file=sys.stderr)
        return 2
    config = _configuration()
    if config is None:
        print("Set LEDGERLENS_TRACE_PROJECT and LEDGERLENS_TRACE_KEY before checking.", file=sys.stderr)
        return 2

    run_id = None
    try:
        run_id = _submit(*config, _CHECK_RUN, succeeded=True, duration_ms=0, span_count=0, tool_count=0)
        if run_id is not None:
            if args == _INGEST_ARGS:
                print(f"LangSmith accepted run {run_id}. Verify it in the project dashboard.")
                return 0
            sleep(_INGEST_WAIT_SECONDS)
            with _client(config[1]) as client:
                response = client.get(f"{_RUNS_URL}/{run_id}")
            if response.status_code == HTTPStatus.OK and response.json().get(_RUN_ID) == run_id:
                print(f"Verified LangSmith run {run_id}.")
                return 0
    except Exception:
        # Transport errors and provider responses may include private details.
        pass
    if run_id is None:
        print("Could not confirm that LangSmith accepted the check run.", file=sys.stderr)
    else:
        print(f"LangSmith accepted run {run_id}. Readback could not be verified.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
