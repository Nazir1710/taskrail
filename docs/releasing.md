# Releasing

Merging and pushing never publish anything. A tag `vX.Y.Z` runs
[`release.yml`](../.github/workflows/release.yml), which repeats all tests, builds the packages and
images and keeps them as artifacts of the workflow run. The repository owner explicitly dispatches
the release workflow on that tag to publish it.

## Set up once

1. In the repository settings create the environment `release`. Add the required reviewer and
   allow only tags that match `v*`. Review protection availability for the repository's visibility
   and GitHub plan. If self-review is disabled, use a second designated reviewer.
2. Protect tags that match `v*`, so that only you can create them.
3. For PyPI, add a [trusted publisher](https://docs.pypi.org/trusted-publishers/) for the project
   `taskrail-sdk` with this repository, the workflow `release.yml` and the environment `release`. No
   token is stored. Only the SDK goes to PyPI; the server packages carry a classifier with which PyPI
   refuses them.
4. Leave `TASKRAIL_PUBLISH` disabled for the first hosted check. Enable it only when the owner
   is ready to review and dispatch publication. [GitHub environment protection rules](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments).

## Before first publication

- Review the archived records plan before applying it. Keep the private archive and original
  engineering records outside the public file set.
- In the owner's checkout, inspect the actual tracked and staged paths and any paths newly eligible
  for Git. Ignore rules do not exclude files Git already tracks.

  ```bash
  git ls-files --cached
  git ls-files --cached --ignored --exclude-standard
  git ls-files --others --exclude-standard
  git diff --cached --name-status
  ```

- Review the complete proposed file set and any history that will become public for credentials,
  private reports and review images, local environment files, generated dependencies, large
  unnecessary binaries, machine paths, and personal or portfolio material. Include the functional
  dashboard, product images, architecture and security docs, regression tests, benchmark results,
  licenses, and third-party notices.
- Verify the owner identity and signing key, then check documentation links from the proposed
  public tree. Run the release checklist on the exact files intended for publication.

## Checklist

1. `CI` is green on the commit, including its first run on GitHub.
2. The version is the same everywhere. It is in every `pyproject.toml`, in
   `apps/dashboard/package.json` and in `apps/dashboard/openapi.json`; `tests/unit/test_repository.py`
   compares them.
3. [CHANGELOG.md](../CHANGELOG.md) has a section for the version with today's date, and the
   [runbook](operations/runbooks.md#upgrade) has the steps for upgrading.
4. The packages are complete and work in an empty environment:

   ```bash
   uv run python tools/check_packages.py --output dist --version X.Y.Z
   ```

5. Rehearse the [local demo upgrade](operations/runbooks.md#upgrade-an-existing-local-demo-to-020)
   on a disposable copy of the previous data. Verify the backup, migration, sign-in, a test job
   and restoration before upgrading the existing demo.
6. The public stack passes `deploy/verify_public.py`.
7. If the engine changed, the [benchmarks](benchmarks.md) were repeated and the results committed.
8. `uvx pip-audit` and `npm audit` report nothing that affects TaskRail.
9. Tag and push: `git tag -s vX.Y.Z -m "TaskRail X.Y.Z"`, then `git push origin vX.Y.Z`.
10. Inspect the artifacts of the tag run. As the account that owns this repository, dispatch the
    same workflow on the exact tag with `gh workflow run release.yml --ref vX.Y.Z -f publish=true`.
    It repeats the checks and builds. Review the artifacts and approve the `release` environment.
11. Publish the draft release on GitHub with the section of the changelog as its notes.
12. Install what was published in an empty environment and run the quick start.

## If something is wrong

A version on PyPI cannot be replaced, and an image tag should not be. Yank the package, say in the
release what is wrong, fix it and release the next patch version. Never move a tag.
