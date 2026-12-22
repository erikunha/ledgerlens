"""The replay bundle: the trace of an execution, written to a file, redacted and with the manifest that says what it is.

Why it exists: the phase R2 will repeat an execution without calling any model. For that it needs a recorded trace, in
the public contract format (`TraceEvent`), that anyone can read, play in a browser and check by hash. The bundle is that
file: the events as JSON lines, plus a manifest that declares the mode, the origin, the count and the hash of each part.

What the bundle carries is a recording, never a live run in progress: no key and no network, and one single mode from
the first line to the last. The write path checks that before any file exists: a set with more than one mode is
refused, because there is no honest single label for the manifest, and a set with the mode `live_agent` is refused
unless the capture kind says that a real model produced it, because a fixture is not a live run and a live run is
not a fixture. The `mode` in the manifest is then the one mode every event carries, and the note says in words what
the recording is, so that nobody has to infer it from the format (ADR-075).

The redaction happens at the event boundary, in `ledgerlens.observability.trace_event`. The bundle does not trust that
and checks again when it reads: if the text of the events file or of the manifest changes with the redaction, there is
a key inside it and the bundle does not open. The `note` and the `scenario` are free text from the caller, so they go
through the same `redact` on the way in. There is a single source of pattern.

The integrity check is by hash: the manifest keeps the sha256 of each file, and `load_bundle` refuses a tampered
bundle. It is what allows the bundle hash to be cited as proof that the replay is the same one as always. What the
manifest declares is also checked against what the events say: the run id has to be the run id of the events, and the
directory has to hold exactly the files the manifest declares, with nothing smuggled beside them.

The manifest also declares the provenance of the recording: the kind of the capture, the moment of the capture, the
model profile, the commit of the code, the hash of the prompt, the policy version and the version of the redaction.
Every one of those fields is optional and it is written only when the bundle declares it, because a field that
cannot be computed is better absent than invented. A bundle that declares no provenance keeps the manifest of the
previous version, key for key, so the files of the two versions are the same bytes.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ledgerlens.observability.callbacks import redact
from ledgerlens.observability.trace_event import SNAPSHOT_PATTERN, TraceEvent, TraceMode, TraceSink

if TYPE_CHECKING:
    from ledgerlens.replay.postgres import StoredRecording

BUNDLE_SCHEMA_VERSION = "1"
POSTGRES_SNAPSHOT_KIND = "postgres-projection-v1"
EVENTS_FILE = "events.jsonl"
MANIFEST_FILE = "manifest.json"
DEFAULT_NOTE = (
    "Deterministic execution, with the scripted model and the recorded exchange rate. "
    "This is not a live execution and it calls no model."
)

# The commit of the code, in the shape the bundle contract of the design package demands: forty lowercase
# hexadecimal characters, so that anybody can check the claim against the repository.
CODE_SHA_PATTERN = re.compile(r"^[a-f0-9]{40}$")

# The two kinds of capture the bundle contract of the design package accepts: a real model run and a fixture.
CAPTURE_KINDS = ("real_model_recorded", "scripted_fixture")

# The kind of capture that admits a recording of a real model, and therefore the only one that admits events with the
# mode `live_agent`. Every other kind, including the absence of a kind, is refused by the write path (ADR-075).
LIVE_CAPTURE_KIND = "real_model_recorded"

# The shape of an ISO 8601 moment with a time zone, the same one the interface accepts for the moment of the
# capture. It lives here so the bundle refuses a moment the interface would not be able to read.
RECORDED_AT_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$")

# The optional fields of the contract, in the order the manifest declares them.
PROVENANCE_FIELDS = (
    "capture_kind",
    "recorded_at",
    "model_profile",
    "model_profiles",
    "code_sha",
    "prompt_hash",
    "policy_version",
    "redaction_version",
)


class BundleError(Exception):
    """The bundle does not open or does not get written: the hash is wrong, there is a secret inside, an event is
    invalid, the events have no honest single mode or the provenance is outside the contract."""


@dataclass(frozen=True)
class BundleManifest:
    """What the bundle says about itself."""

    run_id: str
    mode: TraceMode
    scenario: str
    events: int
    files: dict[str, str] = field(default_factory=dict)
    snapshot_sha256: str | None = None
    created_at: str = ""
    note: str = DEFAULT_NOTE
    capture_kind: str | None = None
    recorded_at: str | None = None
    model_profile: str | None = None
    model_profiles: dict[str, str] | None = None
    code_sha: str | None = None
    prompt_hash: str | None = None
    policy_version: str | None = None
    redaction_version: str | None = None
    memory_snapshot_sha256: str | None = None

    snapshot_sha256_kind: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """The manifest as a dictionary, with what the reader needs to check it."""
        data: dict[str, Any] = {
            "bundle_schema_version": BUNDLE_SCHEMA_VERSION,
            "run_id": self.run_id,
            "mode": self.mode,
            "scenario": self.scenario,
            "events": self.events,
            "files": self.files,
            "created_at": self.created_at,
            "note": self.note,
        }
        if self.snapshot_sha256_kind:
            data["snapshot_sha256_kind"] = self.snapshot_sha256_kind
        if self.snapshot_sha256:
            data["snapshot_sha256"] = self.snapshot_sha256
        if self.memory_snapshot_sha256:
            # The digest of the snapshot of the memory of the run: a replay of an old case reads the memory of
            # its generation, and the reader of the bundle checks it against the file of the snapshot.
            data["memory_snapshot_sha256"] = self.memory_snapshot_sha256
        if self.model_profiles:
            # The model of each slot of the run, when the run used more than one. The map is the division of work
            # the recording shows, and it is what lets a reader see which model did which task (ADR-078).
            data["model_profiles"] = dict(self.model_profiles)
        # The provenance is declared field by field: a field the bundle does not declare never reaches the file.
        for name in PROVENANCE_FIELDS:
            value = getattr(self, name)
            if value:
                data[name] = value
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BundleManifest:
        """The manifest back, from the dictionary read from the file."""
        return cls(
            run_id=str(data["run_id"]),
            mode=data["mode"],
            scenario=str(data["scenario"]),
            events=int(data["events"]),
            files=dict(data.get("files") or {}),
            snapshot_sha256=data.get("snapshot_sha256"),
            snapshot_sha256_kind=data.get("snapshot_sha256_kind"),
            created_at=str(data.get("created_at") or ""),
            note=str(data.get("note") or DEFAULT_NOTE),
            capture_kind=_optional_text(data.get("capture_kind")),
            recorded_at=_optional_text(data.get("recorded_at")),
            model_profile=_optional_text(data.get("model_profile")),
            model_profiles=_optional_map(data.get("model_profiles")),
            code_sha=_optional_text(data.get("code_sha")),
            prompt_hash=_optional_text(data.get("prompt_hash")),
            policy_version=_optional_text(data.get("policy_version")),
            redaction_version=_optional_text(data.get("redaction_version")),
            memory_snapshot_sha256=_optional_text(data.get("memory_snapshot_sha256")),
        )


def _optional_text(value: Any) -> str | None:
    """A field of the manifest that is either a text or nothing at all."""
    if value is None:
        return None
    return str(value) or None


def _optional_map(value: Any) -> dict[str, str] | None:
    """A field of the manifest that is either a map of names or nothing at all.

    Why the map is read strictly: the field says which model ran which slot of the run, and a map with a value
    that is not a name would say something the reader cannot check.
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        raise BundleError("the model_profiles of the manifest is not a map of names")
    return {str(key): str(item) for key, item in value.items()}


def _sha256(path: Path) -> str:
    """The hash of the file, for the manifest."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_bundle(
    directory: Path,
    events: list[TraceEvent],
    *,
    scenario: str,
    snapshot_sha256: str | None = None,
    snapshot_sha256_kind: str | None = None,
    note: str = DEFAULT_NOTE,
    capture_kind: str | None = None,
    recorded_at: str | None = None,
    model_profile: str | None = None,
    model_profiles: dict[str, str] | None = None,
    code_sha: str | None = None,
    prompt_hash: str | None = None,
    policy_version: str | None = None,
    redaction_version: str | None = None,
    memory_snapshot: Any = None,
) -> BundleManifest:
    """Writes the bundle and returns the manifest.

    The events are validated before any file is written: a set with more than one mode is refused, because the manifest
    can carry only one honest label, and a set with the mode `live_agent` is refused unless the capture kind is
    `real_model_recorded`, because a fixture is not a live run and a live run published as a fixture is a lie
    (ADR-075). The events go out in sequence order, one per line, and the manifest declares the single mode they all
    share. The manifest is written afterwards, with the hash of each file, and it is what closes the package.

    The provenance of the contract is optional and it is checked before anything is written: a commit hash outside
    the shape of a commit, a capture kind outside the contract and a moment outside the shape the interface accepts
    are refused, because a claim that cannot be checked is worse than no claim.

    The moment of the capture, `recorded_at`, defaults to the moment the bundle was written, which is `created_at`,
    as soon as the bundle declares any provenance at all. A bundle that declares no provenance keeps the manifest of
    the previous version, key for key, so the files of the two versions are the same bytes.
    """
    _check_provenance(capture_kind=capture_kind, recorded_at=recorded_at, code_sha=code_sha)
    _check_snapshot(snapshot_sha256, snapshot_sha256_kind, events)
    if not events:
        raise BundleError("a bundle with no event at all serves nothing")
    modes = {event.mode for event in events}
    if "live_agent" in modes and capture_kind != LIVE_CAPTURE_KIND:
        raise BundleError(
            "a recording of a live run only becomes a bundle when the capture kind declares a real model: "
            f"{LIVE_CAPTURE_KIND}"
        )
    if len(modes) != 1:
        raise BundleError("the events do not have a single mode, so the manifest has no honest label")
    mode = modes.pop()
    run_ids = {event.run_id for event in events}
    if len(run_ids) != 1:
        raise BundleError("the events do not have a single run id, so the manifest has no honest run id")
    # The note and the scenario are free text from the caller, the same as a payload value: they pass through the
    # single redaction source before they reach the manifest.
    scenario = redact(scenario)
    note = redact(note)
    directory.mkdir(parents=True, exist_ok=True)
    events_path = directory / EVENTS_FILE
    ordered = sorted(events, key=lambda item: item.seq)
    lines = [event.to_json() for event in ordered]
    events_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    created_at = datetime.now(UTC).isoformat(timespec="seconds")
    # The capture happened when the bundle was written, so the moment of the capture is the moment of the write,
    # unless the caller states another one. A bundle that declares no provenance at all keeps the manifest of the
    # previous version, key for key, and then the moment stays only in created_at.
    if recorded_at is None and any(
        value is not None
        for value in (
            capture_kind,
            model_profile,
            model_profiles,
            code_sha,
            prompt_hash,
            policy_version,
            redaction_version,
        )
    ):
        recorded_at = created_at

    files = {EVENTS_FILE: _sha256(events_path)}
    memory_snapshot_sha256: str | None = None
    if memory_snapshot is not None:
        # The snapshot of the memory of the run travels with the bundle, so a replay of an old case reads the
        # memory of its generation and the reader of the bundle can check it (ADR-073).
        from ledgerlens.memory.snapshot import SNAPSHOT_FILE, write_snapshot

        snapshot_path = directory / SNAPSHOT_FILE
        write_snapshot(snapshot_path, memory_snapshot)
        files[SNAPSHOT_FILE] = _sha256(snapshot_path)
        memory_snapshot_sha256 = memory_snapshot.digest

    manifest = BundleManifest(
        run_id=ordered[0].run_id,
        mode=mode,
        scenario=scenario,
        events=len(events),
        files=files,
        snapshot_sha256=snapshot_sha256,
        snapshot_sha256_kind=snapshot_sha256_kind,
        created_at=created_at,
        note=note,
        capture_kind=capture_kind,
        recorded_at=recorded_at,
        model_profile=model_profile,
        model_profiles=dict(model_profiles) if model_profiles else None,
        code_sha=code_sha,
        prompt_hash=prompt_hash,
        policy_version=policy_version,
        redaction_version=redaction_version,
        memory_snapshot_sha256=memory_snapshot_sha256,
    )
    (directory / MANIFEST_FILE).write_text(
        json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


def _check_provenance(*, capture_kind: str | None, recorded_at: str | None, code_sha: str | None) -> None:
    """The provenance of the bundle, checked against the contract before any file exists."""
    if code_sha is not None and not CODE_SHA_PATTERN.match(code_sha):
        raise BundleError("the code_sha is not the shape of a commit: forty lowercase hexadecimal characters")
    if capture_kind is not None and capture_kind not in CAPTURE_KINDS:
        raise BundleError(f"the capture_kind is not one of the kinds of the contract: {list(CAPTURE_KINDS)}")
    if recorded_at is not None and not RECORDED_AT_PATTERN.match(recorded_at):
        raise BundleError("the recorded_at is not an ISO 8601 moment with a time zone")


def _check_snapshot(digest: str | None, kind: str | None, events: list[TraceEvent]) -> None:
    """Verify the PostgreSQL generation identifier while preserving the historical hash semantics."""
    if kind is None:
        # Historical events may omit the hash. When present, it identifies the same snapshot.
        if digest and any(event.snapshot_sha256 not in (None, digest) for event in events):
            raise BundleError("event snapshot_sha256 differs from the manifest")
        return
    if kind != POSTGRES_SNAPSHOT_KIND:
        raise BundleError("unsupported snapshot_sha256_kind")
    if not isinstance(digest, str) or not SNAPSHOT_PATTERN.fullmatch(digest):
        raise BundleError("invalid snapshot_sha256 for the PostgreSQL projection")
    if any(event.snapshot_sha256 != digest for event in events):
        raise BundleError("event snapshot_sha256 differs from the manifest")


def read_bundle_files(directory: Path) -> dict[str, bytes]:
    """Read the static bundle files, including the original manifest bytes."""
    files: dict[str, bytes] = {}
    try:
        for path in directory.iterdir():
            if path.name.startswith("."):
                continue
            if path.is_symlink() or not path.is_file():
                raise BundleError(f"invalid bundle entry: {path.name}")
            files[path.name] = path.read_bytes()
    except OSError as exc:
        raise BundleError(f"cannot read bundle in {directory}") from exc
    return files


def validate_bundle_files(files: dict[str, bytes]) -> tuple[BundleManifest, list[TraceEvent]]:
    """Apply the same validation to static bundle bytes and recordings from the database."""
    try:
        raw_manifest = files[MANIFEST_FILE].decode("utf-8")
        raw_events = files[EVENTS_FILE].decode("utf-8")
        if redact(raw_events) != raw_events:
            raise BundleError("the bundle has something that looks like a key inside")
        if redact(raw_manifest) != raw_manifest:
            raise BundleError("the manifest has something that looks like a key inside")
        manifest = BundleManifest.from_dict(json.loads(raw_manifest))
        if EVENTS_FILE not in manifest.files or MANIFEST_FILE in manifest.files:
            raise BundleError("invalid bundle file manifest")
        if set(files) != {MANIFEST_FILE, *manifest.files}:
            raise BundleError("the bundle has missing or extra files")
        for name, digest in manifest.files.items():
            if hashlib.sha256(files[name]).hexdigest() != digest:
                raise BundleError(f"the hash of {name} does not match the manifest")
        events = [TraceEvent.from_dict(json.loads(line)) for line in raw_events.splitlines() if line.strip()]
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise BundleError("invalid bundle manifest or events") from exc
    _check_snapshot(manifest.snapshot_sha256, manifest.snapshot_sha256_kind, events)
    if len(events) != manifest.events:
        raise BundleError("the manifest says one number of events and the file has another")
    if [event.seq for event in events] != list(range(1, len(events) + 1)):
        raise BundleError("the sequence of the bundle has a gap or a repetition")
    modes = {event.mode for event in events}
    if modes != {manifest.mode}:
        raise BundleError("the events of the bundle do not have the same mode the manifest declares")
    if manifest.mode == "live_agent" and manifest.capture_kind != LIVE_CAPTURE_KIND:
        # The read path applies the rule of the write path: a bundle that declares a live mode with a kind that does
        # not admit it does not open, so a bundle assembled by hand on the disk cannot lie about what it is (ADR-075).
        raise BundleError(
            "the bundle declares the mode live_agent and a capture kind that does not admit a recording of a real "
            f"model: {manifest.capture_kind}"
        )
    run_ids = {event.run_id for event in events}
    if run_ids != {manifest.run_id}:
        raise BundleError("the run id of the manifest is not the run id of the events")
    return manifest, events


def load_bundle(source: Path | StoredRecording) -> tuple[BundleManifest, list[TraceEvent]]:
    """Read and validate a static bundle or a recording from PostgreSQL."""
    if isinstance(source, Path):
        return validate_bundle_files(read_bundle_files(source))

    from ledgerlens.replay.postgres import recording_files

    return validate_bundle_files(recording_files(source))


def replay(source: Path | StoredRecording, sink: TraceSink) -> list[TraceEvent]:
    """Replay the recorded events in their validated order to the supplied sink."""
    _, events = load_bundle(source)
    for event in events:
        sink.append(event)
    return events


def bundle_digest(source: Path | StoredRecording) -> str:
    """Return the SHA-256 of the original manifest bytes."""
    if isinstance(source, Path):
        return _sha256(source / MANIFEST_FILE)

    load_bundle(source)
    return source.digest
