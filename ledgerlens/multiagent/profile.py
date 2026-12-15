"""Load a portable synthetic case bundle and assemble it from approved source fields."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ledgerlens.classic_store import open_ledger
from ledgerlens.config import PROJECT_ROOT
from ledgerlens.embeddings import OFFLINE_DIMENSION, OFFLINE_EMBEDDING_ID, OfflineEmbeddings
from ledgerlens.ledger import CHARGEBACKS, CUSTOMERS, EVENTS, FX, MERCHANTS, REFUNDS, TRANSACTIONS

LANGUAGE = "pt-BR"
FORMAT_VERSION = "1"
FX_FIXTURE_SOURCE = "BCE (fixture Frankfurter)"
RESOURCE_NAME = "resources.json"
MANIFEST_NAME = "manifest.json"
DEFAULT_PROFILE_MANIFEST = PROJECT_ROOT / "profiles" / LANGUAGE / MANIFEST_NAME
_MAX_RESOURCE_BYTES = 256 * 1024
_SHA256 = r"^[a-f0-9]{64}$"
_SOURCE_CASES = {"EC-01": "C-0412", "EC-05": "C-0205", "EC-11": "C-0412"}
_DUPLICATE_CASE = "EC-05"
_TRANSACTION_IDS = ("TX-2048", "TX-2060", "TX-2061")
_QUOTE_DATES = ("2026-10-15", "2026-10-20")
_REFERENCE_KEY = "EUR:BRL:2026-10-20"
_FX_RATE = r"^[0-9]+\.[0-9]+$"
_POLICY_ANCHORS = {
    "chargeback-handling": ("overview", "stages", "reason-codes", "response-deadline"),
    "cross-currency-refunds": (
        "fx-at-refund-date",
        "charge-fx-at-capture",
        "merchant-fx-markup",
        "standard-plan",
        "reading-the-difference",
        "rounding",
        "unsupported-currencies",
        "customer-explanation",
    ),
    "duplicate-charges": ("detection-rule", "not-duplicates", "time-gap", "checks-before-recommending"),
    "escalation-and-review": ("when-to-escalate", "missing-data", "no-guessing"),
    "fees-and-pricing": ("processing-fee", "fx-markup-is-not-a-fee"),
    "fx-reference-rates": ("source", "weekends-holidays", "service-unavailable", "comparing-with-applied"),
    "refund-policy": (
        "refund-window",
        "full-and-partial",
        "refund-statuses",
        "processing-time",
        "refund-payment-method",
    ),
    "settlement-schedule": ("period", "components", "net-formula", "payout-timing", "status"),
}

# Fixed columns define the portable ledger format used by the export and its readers.
_LEDGER_FIELDS = {
    MERCHANTS: (
        "id",
        "name",
        "country",
        "category",
        "settlement_currency",
        "fx_plan",
        "refund_window_days",
        "onboarded_at",
    ),
    CUSTOMERS: ("id", "display_name", "country", "billing_currency", "created_at"),
    TRANSACTIONS: (
        "id",
        "merchant_id",
        "customer_id",
        "amount_minor",
        "currency",
        "method",
        "card_brand",
        "status",
        "created_at",
        "captured_at",
        "origin",
    ),
    FX: (
        "id",
        "transaction_id",
        "refund_id",
        "kind",
        "from_currency",
        "to_currency",
        "applied_rate",
        "applied_at",
    ),
    REFUNDS: (
        "id",
        "transaction_id",
        "requested_amount_minor",
        "requested_currency",
        "payout_amount_minor",
        "payout_currency",
        "fx_applied_id",
        "status",
        "reason",
        "created_at",
        "resolved_at",
    ),
    CHARGEBACKS: (
        "id",
        "transaction_id",
        "amount_minor",
        "currency",
        "reason_code",
        "stage",
        "opened_at",
        "deadline",
        "resolved_at",
    ),
    EVENTS: (
        "event_id",
        "event_uid",
        "occurred_at",
        "type",
        "aggregate_type",
        "aggregate_id",
        "origin",
        "ingested_at",
    ),
}


class ProfileError(ValueError):
    """The portable bundle is unavailable or incompatible with this loader."""


class _ProfileModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class _Embedding(_ProfileModel):
    id: str
    dimension: int


class _Manifest(_ProfileModel):
    schema_version: Literal["1"]
    language: Literal["pt-BR"]
    resource: str
    resource_sha256: str = Field(pattern=_SHA256)
    corpus_sha256: str = Field(pattern=_SHA256)
    index_sha256: str = Field(pattern=_SHA256)
    fixtures_sha256: str = Field(pattern=_SHA256)
    embedding: _Embedding


class CaseFixture(_ProfileModel):
    """An approved synthetic question and its service-side account and FX condition."""

    case_id: str = Field(pattern=r"^EC-[0-9]{2}$")
    account_id: str = Field(pattern=r"^C-[0-9]{4}$")
    question: str = Field(min_length=1, max_length=2000)
    missing_fx: str | None


class PolicyChunk(_ProfileModel):
    """A citable synthetic policy excerpt independent of retrieval ranking."""

    chunk_id: str
    document: str
    section: str
    topic: str
    version: str
    language: Literal["pt-BR"]
    text: str
    fiction: str


class FxQuote(_ProfileModel):
    """An approved offline FX quote described separately from an applied rate."""

    from_currency: str = Field(pattern=r"^[A-Z]{3}$")
    to_currency: str = Field(pattern=r"^[A-Z]{3}$")
    used_date: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    source: str
    rate: str = Field(pattern=_FX_RATE)

    @property
    def key(self) -> str:
        return f"{self.from_currency}:{self.to_currency}:{self.used_date}"


class _Resources(_ProfileModel):
    cases: tuple[CaseFixture, ...]
    policies: tuple[PolicyChunk, ...]
    quotes: tuple[FxQuote, ...]
    ledger: dict[str, list[list[int | str | None]]]


@dataclass(frozen=True)
class Profile:
    """Verified, immutable inputs for the synthetic investigation and its auditor."""

    identity: str
    language: str
    cases: Mapping[str, CaseFixture]
    policies: Mapping[str, PolicyChunk]
    quotes: Mapping[str, FxQuote]
    policy_vectors: Mapping[str, tuple[float, ...]]
    accounts: frozenset[str]
    _ledger: bytes

    def ledger_records(self) -> dict[str, list[dict[str, int | str | None]]]:
        """Decode fresh copies of the versioned records for seeding and integrity checks."""
        ledger = json.loads(self._ledger)
        return {
            table: [dict(zip(fields, row, strict=True)) for row in ledger[table]]
            for table, fields in _LEDGER_FIELDS.items()
        }


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_bytes(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _unique_json(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ProfileError("The profile contains duplicate keys.")
    return values


def _read_bytes(path: Path) -> bytes:
    if not path.is_file():
        raise ProfileError("The profile file is unavailable.")
    with path.open("rb") as handle:
        data = handle.read(_MAX_RESOURCE_BYTES + 1)
    if len(data) > _MAX_RESOURCE_BYTES:
        raise ProfileError("The synthetic profile file exceeds the size limit.")
    return data


def _resource_path(root: Path, path: str) -> Path:
    relative = Path(path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ProfileError("The resource must be contained in the profile directory.")
    candidate = (root / relative).resolve()
    if not candidate.is_relative_to(root):
        raise ProfileError("The resource must be contained in the profile directory.")
    return candidate


def _vectors(policies: tuple[PolicyChunk, ...]) -> dict[str, tuple[float, ...]]:
    ordered = sorted(policies, key=lambda policy: policy.chunk_id)
    vectors = OfflineEmbeddings().embed_documents([policy.text for policy in ordered])
    if len(vectors) != len(ordered) or any(len(vector) != OFFLINE_DIMENSION for vector in vectors):
        raise ProfileError("Incompatible embedding dimension in the policy index.")
    return {policy.chunk_id: tuple(vector) for policy, vector in zip(ordered, vectors, strict=True)}


def _fingerprints(resources: _Resources, vectors: dict[str, tuple[float, ...]]) -> dict[str, str]:
    data = resources.model_dump(mode="json")
    fixture_keys = ("cases", "ledger", "quotes")
    return {
        "corpus_sha256": _digest(_json_bytes(data["policies"])),
        "index_sha256": _digest(_json_bytes(vectors)),
        "fixtures_sha256": _digest(_json_bytes({key: data[key] for key in fixture_keys})),
    }


def _index[T](items: tuple[T, ...], key: Callable[[T], str]) -> Mapping[str, T]:
    indexed = {key(item): item for item in items}
    if not indexed or len(indexed) != len(items):
        raise ProfileError("The profile contains missing or duplicate identifiers.")
    return MappingProxyType(indexed)


def bundled_resource(name: str) -> Path:
    """Locate a packaged profile file in a source checkout or an installed wheel."""
    source = DEFAULT_PROFILE_MANIFEST.parent / name
    return source if source.is_file() else Path(__file__).parent / "data" / LANGUAGE / name


def load_profile(path: Path | str | None = None) -> Profile:
    """Verify a standalone bundle before exposing any source to tools."""
    try:
        manifest_path = Path(path or bundled_resource(MANIFEST_NAME)).resolve()
        manifest_data = json.loads(_read_bytes(manifest_path), object_pairs_hook=_unique_json)
        manifest = _Manifest.model_validate(manifest_data)
        if (manifest.embedding.id, manifest.embedding.dimension) != (OFFLINE_EMBEDDING_ID, OFFLINE_DIMENSION):
            raise ProfileError("Incompatible embedding identifier or dimension.")
        resource_bytes = _read_bytes(_resource_path(manifest_path.parent, manifest.resource))
        if _digest(resource_bytes) != manifest.resource_sha256:
            raise ProfileError("The resource hash does not match.")
        json.loads(resource_bytes, object_pairs_hook=_unique_json)
        resources = _Resources.model_validate_json(resource_bytes)
        cases = _index(resources.cases, lambda case: case.case_id)
        policies = _index(resources.policies, lambda policy: policy.chunk_id)
        quotes = _index(resources.quotes, lambda quote: quote.key)
        vectors = _vectors(resources.policies)
        for key, expected in _fingerprints(resources, vectors).items():
            if getattr(manifest, key) != expected:
                raise ProfileError(f"The profile hash does not match ({key}).")
        if set(resources.ledger) != set(_LEDGER_FIELDS) or any(
            len(row) != len(fields) for table, fields in _LEDGER_FIELDS.items() for row in resources.ledger[table]
        ):
            raise ProfileError("Incompatible synthetic ledger structure.")
        if any(len({row[0] for row in rows}) != len(rows) for rows in resources.ledger.values()):
            raise ProfileError("The synthetic ledger contains duplicate identifiers.")
        accounts = frozenset(row[0] for row in resources.ledger[CUSTOMERS] + resources.ledger[MERCHANTS])
        if any(case.account_id not in accounts for case in cases.values()):
            raise ProfileError("A case has no account in the synthetic ledger.")
        return Profile(
            _digest(_json_bytes(manifest_data)),
            manifest.language,
            cases,
            policies,
            quotes,
            MappingProxyType(vectors),
            accounts,
            _json_bytes(resources.ledger),
        )
    except ProfileError:
        raise
    except (OSError, ValueError, RuntimeError):
        raise ProfileError("Incompatible profile format or file.") from None


def _export_cases(private_root: Path, duplicate_question: str) -> list[CaseFixture]:
    path = _resource_path(private_root, "data/eval/eval_cases.jsonl")
    selected = {}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            case_id = row["id"]
            if case_id in _SOURCE_CASES:
                question = row["question"]
                if case_id == _DUPLICATE_CASE:
                    question = duplicate_question
                selected[case_id] = CaseFixture(
                    case_id=case_id,
                    account_id=_SOURCE_CASES[case_id],
                    question=question,
                    missing_fx=_REFERENCE_KEY if row["fx_fault"] is True else None,
                )
    return [selected[case_id] for case_id in _SOURCE_CASES]


def _export_policies(private_root: Path, fiction: str) -> list[PolicyChunk]:
    from ledgerlens.retrieval import load_policy_documents

    with TemporaryDirectory(prefix="ledgerlens-policy-export-") as temp:
        directory = Path(temp)
        for name in _POLICY_ANCHORS:
            source = _resource_path(private_root, f"data/policies/{name}.md")
            (directory / source.name).write_bytes(_read_bytes(source))
        documents = load_policy_documents(directory)
    selected = []
    for doc in documents:
        meta = doc.metadata
        chunk_id = meta["chunk_id"]
        document = meta["document"]
        anchors = _POLICY_ANCHORS[document]
        anchor = chunk_id.split("#", 1)[1]
        base, _, part = anchor.rpartition("-")
        if anchor in anchors or (base in anchors and part.isdigit()):
            selected.append(
                PolicyChunk(
                    chunk_id=chunk_id,
                    document=document,
                    section=meta["section"],
                    topic=meta["topic"],
                    version=meta["version"],
                    language=meta["language"],
                    text=doc.page_content,
                    fiction=fiction,
                )
            )
    return sorted(selected, key=lambda policy: policy.chunk_id)


def _export_quotes(private_root: Path) -> list[FxQuote]:
    quotes = []
    for day in _QUOTE_DATES:
        path = _resource_path(private_root, f"data/fixtures/fx/{day}_EUR_BRL.json")
        row = json.loads(_read_bytes(path), parse_float=Decimal)
        quotes.append(
            FxQuote(
                from_currency=row["base"],
                to_currency="BRL",
                used_date=row["date"],
                source=FX_FIXTURE_SOURCE,
                rate=str(row["rates"]["BRL"]),
            )
        )
    return quotes


def _export_ledger() -> dict[str, list[list[Any]]]:
    from ledgerlens.eval.dataset import build_sample_ledger

    transaction_marks = ",".join("%s" for _ in _TRANSACTION_IDS)
    tx = f"SELECT id FROM transactions WHERE id IN ({transaction_marks})"
    tx_filter = f"IN ({tx})"
    filters = {
        MERCHANTS: f"id IN (SELECT merchant_id FROM transactions WHERE id {tx_filter})",
        CUSTOMERS: f"id IN (SELECT customer_id FROM transactions WHERE id {tx_filter})",
        TRANSACTIONS: f"id {tx_filter}",
        FX: f"transaction_id {tx_filter}",
        REFUNDS: f"transaction_id {tx_filter}",
        CHARGEBACKS: f"transaction_id {tx_filter}",
        EVENTS: (
            f"aggregate_id {tx_filter} OR aggregate_id IN (SELECT id FROM refunds WHERE transaction_id {tx_filter})"
        ),
    }
    ledger = {}
    with TemporaryDirectory(prefix="ledgerlens-profile-export-") as temp:
        path = build_sample_ledger(Path(temp) / "ledger.ref.json")
        with closing(open_ledger(path)) as conn:
            for table, fields in _LEDGER_FIELDS.items():
                columns = ",".join(fields)
                selector = filters[table]
                params = _TRANSACTION_IDS * (selector.count("%s") // len(_TRANSACTION_IDS))
                sql = f"SELECT {columns} FROM {table} WHERE {selector} ORDER BY {fields[0]}"  # noqa: S608
                ledger[table] = [[row[field] for field in fields] for row in conn.execute(sql, params)]
    return ledger


def assemble_profile(private_root: Path, output: Path) -> Path:
    """Package approved prompts, policy chunks and quote fields with public scenario ledger inputs."""
    root = private_root.resolve()
    labels = json.loads(bundled_resource("export.json").read_text(encoding="utf-8"))
    resources = _Resources(
        cases=tuple(_export_cases(root, labels["duplicate_question"])),
        policies=tuple(_export_policies(root, labels["fiction"])),
        quotes=tuple(_export_quotes(root)),
        ledger=_export_ledger(),
    )
    payload = (resources.model_dump_json(indent=2) + "\n").encode()
    manifest = _Manifest(
        schema_version=FORMAT_VERSION,
        language=LANGUAGE,
        resource=RESOURCE_NAME,
        resource_sha256=_digest(payload),
        embedding=_Embedding(id=OFFLINE_EMBEDDING_ID, dimension=OFFLINE_DIMENSION),
        **_fingerprints(resources, _vectors(resources.policies)),
    )
    output.mkdir(parents=True, exist_ok=True)
    (output / RESOURCE_NAME).write_bytes(payload)
    path = output / MANIFEST_NAME
    path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return path


def main() -> None:
    """Run the private-root profile assembly as a standalone module."""
    parser = argparse.ArgumentParser(description="Assemble the portable synthetic pt-BR profile.")
    parser.add_argument("--private-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    print(assemble_profile(options.private_root, options.output))


if __name__ == "__main__":
    main()
