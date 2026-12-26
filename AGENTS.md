# Conventions of LedgerLens

LedgerLens uses LangChain to investigate payments and LangGraph to coordinate case review.

## Language
- Write prompts, examples, policy data and primary documentation in English.
- Keep the English and Brazilian Portuguese interface labels and READMEs in sync. Translated guides live in `docs/pt-BR/`.
- Code identifiers (modules, functions, variables) in English.
- No em dash (U+2014) and no en dash (U+2013) in any text.

## Code
- Every module starts with a docstring in English that says what it does and why, written for whoever reads the code for
  the first time.
- Non-obvious lines carry a short comment with the why, not the what.
- Numbers (amounts, exchange rates, fees) come out of functions with `Decimal`, never from the model.
- Test before the code: every tool and chain has a test with the scripted model (`ScriptedChatModel`).

## Evidence for improvements
- Ground each proposed improvement in relevant books or research papers. Cite the original publication and explain which design or evaluation choice it supports.
- Verify its effect in this project. For model changes, compare complete answers and factual precision on the same cases across versions.

## Documentation
- The documentation lives in `docs/`. Links in Markdown (`[workspace](docs/frontend.md)`), never wikilinks.
- Rebuild the indexes with `python scripts/build_docs_index.py` after editing guides or decisions.
- Diagrams in Mermaid whenever a flow, a sequence or a relation is clearer drawn.
- Every decision that restricts future work becomes an ADR in `docs/decisions/`.
- The design package that drives the work is versioned in `docs/design/`, imported by `scripts/import_v3_pack.py`.
- The local planning folders and the local notes stay out of git.

## Before each commit
```bash
bash scripts/gate.sh      # ruff, pytest offline, the check of the export
bash scripts/gate_web.sh  # Streamlit rendering, interactions and published artifact checks
```
The Python gate (`scripts/gate.sh`) is the one that runs everywhere, including in GitHub Actions
(`.github/workflows/gate.yml`). The Streamlit gate runs in a separate job in the same workflow.

## Secrets
- Keep keys out of version control. Use local environment files or deployment secrets. See `.env.example`.
- Use `LEDGERLENS_OFFLINE=1` for scripted investigations without a model key. Database features still require PostgreSQL.
