# Pull Request Merge Checks Design

## Goal

Prevent changes from merging into the default branch unless the repository's existing Python and frontend checks pass and a real embedded-Qdrant indexing path succeeds for a minimal checked-in record.

## CI architecture

Add one pull-request workflow with three independently visible jobs whose stable display names are `Python`, `Frontend`, and `Index integration`. The workflow also runs after pushes to the default branch, uses read-only repository permissions, cancels superseded runs, and installs dependencies from the checked-in Python and npm lockfiles.

`Python` first regenerates the ignored normalized corpus from the 14 checked-in official source volumes, then runs the existing pytest suite, Ruff checks, and strict mypy checks. Regeneration makes the real-corpus tests reproducible in a clean checkout and avoids relying on a developer's ignored build artifacts. `Frontend` runs the existing Vitest suite, ESLint, production build (including TypeScript checking), and the ordinary mocked Playwright browser workflow; the opt-in authenticated live workflow remains skipped. Keeping these jobs separate provides precise required-check failures and permits them to run concurrently.

## Index integration test

Add one small JSONL fixture containing a valid `ProvisionRecord`. A focused integration test loads that record, builds an index through the real embedded Qdrant backend, and searches it successfully. The test injects deterministic dense and sparse embeddings so it exercises local Qdrant collection creation, point conversion and insertion, alias activation, filtering, and retrieval without downloading model weights or relying on external network services.

The fixture remains a single source file; transient Qdrant files and index metadata are created under pytest's temporary directory. The test is part of the normal Python test suite and is also run explicitly by the `Index integration` job so it can be selected as a required status check.

## Merge policy

Configure the default branch to require `Python`, `Frontend`, and `Index integration` to pass before merging. Do not add unrelated approval-count requirements. Preserve any existing branch protections or rulesets discovered at configuration time.

If authenticated GitHub access is unavailable, leave the workflow and check names ready and provide exact manual instructions for enabling the three required checks. A pull request may be merged only after all workflow jobs pass.

## Failure handling and verification

CI fails immediately within the affected job while the other jobs continue independently. Local verification runs the new integration test, the complete Python checks, the complete frontend checks, and a workflow syntax/static validation. After publishing, GitHub's PR check state is the authoritative merge gate.
