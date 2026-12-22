---
type: adr
status: accepted
date: 2026-11-11
---

# ADR-016: English first, with a maintained Brazilian Portuguese translation layer

Status: accepted. Date: 2026-11-11.

## Context

The public workspace serves English and Brazilian Portuguese readers. Reviewers need to compare the displayed answer with the original record, including amounts, transaction IDs and citations.

## Decision

English is the source for code identifiers, comments, docstrings, documentation and tests. Translated documents live under `docs/pt-BR/` and in `README.pt-BR.md`. Update each translated document with its English counterpart. The imported design package keeps its original wording.

The portal defaults to English. Its language selector stores the locale in the URL. The review panel loads matching catalogs from `profiles/en/` and `profiles/pt-BR/`. The public text check permits translated string literals in the presentation modules and tests listed in `PORTUGUESE_UI_STRINGS`. It checks their comments and docstrings separately.

## Alternatives considered

Translating persisted events would change the evidence that supports a decision. A global language setting would affect other visitors. Session-specific presentation keeps the source records stable.

## Consequences

A translated sample question resolves to its canonical text only while the suggested wording is intact. The portal translates known scripted replies by exact match. User edits, unknown responses and downloadable evidence keep their original text.
