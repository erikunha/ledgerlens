# Portable proof of work

A proof links the answer from a recorded investigation to its evidence, verdicts and source commit. The two public catalogs cover scripted runs and recorded model calls. You can verify both offline. See [ADR-097](decisions/ADR-097-the-proof-of-work-carries-the-provenance-and-the-digest-discipline-of-the-catalogs.md).

## Verify the published refund example

After [installing the dependencies](../README.md#run-locally), run these checks from the repository root.

```bash
uv run python scripts/verify_replay_digests.py --bundle data/eval/replay/s01 --published site/replay/s01
uv run python scripts/export_proof_site.py --check
```

The first command compares the published S01 recording with the source bundle. The second checks the proof export against both catalogs. If either command reports a mismatch, inspect the named file before relying on that recording.

## The sections of the artifact and where each one comes from

| Section | Where it comes from | What it may not do |
|---|---|---|
| the claim | the name of the scenario and the question of the bundle | state a result that no claim of the run carries |
| the evidence | the events of the bundle and the evidence of the claims | cut the fields of a record, under ADR-073 |
| the verdicts | the verdicts of the deterministic verifier, re-verified offline | carry a verdict of the NLI model as if the code had given it |
| the provenance | the manifest of the bundle and the index of the catalog | drop the digest of the dataset or the commit |
| the numbers | the reports under `data/eval/` | carry a number that is not in the report it names |
| the recipe | the command of the capture and the commit | name a command that does not reproduce the run |
| the links | the paths of the commit that the artifact names | point at a path of another commit |
| the transcript | the text of every media | be dropped when the media is dropped for the budget |

The artifact validates against the schema of the package,
`docs/design/contracts/schemas/v3-portfolio-proof.schema.json`, which is frozen and is read, never edited. The
schema pins the source commit to sixty four hexadecimal characters, so the artifact carries the sha256 of the
git commit of the bundle, and the page of the proof names the commit itself.

## The rule of the status

The status of the artifact is `draft` or `verified`. It is `verified` only when the digest of the dataset is
there, the commit is there, the digest of every file matches the disk and the offline re-verification passes.
If evidence is missing, the export produces a `draft` and lists the missing items.

## Artifact identifier

The bundle digest identifies a public artifact. Anyone can check the digest against the published bundle. The export includes only the two published catalogs. Visitor runs stay out of the export.

## The numbers come from a report

Every number of the artifact is read from the report it names, with the path and the digest of the report
written next to it. A number that is not in the report fails the build, because a number typed by a person is
a claim and not a measurement.

## The redaction and the privacy of the export

The trace is redacted when it is written, and the finished artifact is scanned again with the `redact` of
`ledgerlens/observability/callbacks.py`, because the artifact carries prose and a report that the trace does
not carry. An export whose content carries a secret like string is refused with the name of the file, and
nothing is written. No artifact carries a key, a session id or a path of a machine.

## The accessibility of the artifact

The catalog always includes the transcript. If `events.jsonl` exceeds 409,600 bytes, the [exporter](../ledgerlens/proof/export.py) sets `media` to `null` and `media_dropped` to `true`. The `links` list still includes the paths from the bundle manifest.

## The export and the gate

The artifacts are published under `site/proof/`, one JSON per artifact with the projection of the schema, and
the index of the catalog for the page. The export lives in `scripts/export_proof_site.py`, next to
`scripts/export_replay_site.py`, and the gate of the repository runs its `--check` mode: a published proof
that does not match its bundle fails the gate. The two catalogs are read and never written, and the export of
the replay site still passes its own check.

In the [portal](frontend.md#inspect-and-download-evidence), open **Project details** and select **Proofs**. Choose a recording and select **Download proof JSON**. From **Recordings**, use **Open proof for this recording** to inspect the same case. The [artifact viewer](../app/artifact_views.py) reads the exported files.
