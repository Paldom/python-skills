# Publish workflow variants

**Contents:** [uv publish instead of the PyPA action](#uv-publish-instead-of-the-pypa-action) ·
[PSR push-to-main](#python-semantic-release-on-push-to-main) ·
[release-please](#release-please-pr-gated) · [TestPyPI rehearsal](#testpypi-rehearsal) ·
[Refreshing action pins](#refreshing-action-pins)

The canonical tag-triggered workflow lives in SKILL.md step 6. All variants
keep the same invariants: deny-all default permissions, `id-token: write` only
where publishing happens, a gated environment, actions pinned to full commit
SHAs (mutable tags get hijacked — tj-actions, March 2025), and tests gating
the upload because a tag push does not inherit the tagged commit's CI status.

## uv publish instead of the PyPA action

`uv publish` auto-detects the OIDC token on GitHub Actions — no token flag, no
secret. Swap the publish job's last step:

```yaml
  publish:
    needs: build
    runs-on: ubuntu-latest
    environment: pypi
    permissions:
      id-token: write
    steps:
      - uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8.0.2
        with:
          name: dist
          path: dist/
      - uses: astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951 # v10.4.2
      - run: uv publish
```

Trade-off vs `pypa/gh-action-pypi-publish`: one tool for the whole pipeline, but
`uv publish` generates no PEP 740 attestations (as of uv 0.14 it uploads
`*.publish.attestation` files it finds next to the artifacts and nothing more), while
the PyPA action makes them automatically under trusted publishing. Re-runs: PyPI
accepts identical files again; another registry needs `--check-url <index url>` to skip
them. A named index (`uv publish --index testpypi`, with `publish-url` under
`[[tool.uv.index]]`) is read from `pyproject.toml`, so that job needs a checkout.

## python-semantic-release on push to main

Fully automated bump + changelog + tag + GitHub Release from conventional
commits. Pair with the tag-triggered publish workflow from SKILL.md: PSR
pushes the tag, the publish workflow uploads. That split keeps the PyPI OIDC
permission out of the job that runs with `contents: write`.

```yaml
# .github/workflows/release.yml
name: Release

on:
  push:
    branches: [main]

permissions: {}

concurrency:
  group: release
  cancel-in-progress: false # never kill a half-finished release

jobs:
  release:
    runs-on: ubuntu-latest
    permissions:
      contents: write # push the bump commit + tag
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          fetch-depth: 0 # PSR silently mis-computes the bump on shallow clones
          persist-credentials: true # this job pushes the bump commit and the tag
          token: ${{ secrets.RELEASE_BOT_TOKEN }} # PAT/App token, NOT GITHUB_TOKEN
      - uses: astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951 # v10.4.2
      - name: Semantic release
        env:
          GH_TOKEN: ${{ secrets.RELEASE_BOT_TOKEN }}
        run: uvx --from python-semantic-release==10.7.0 semantic-release version
```

Why the PAT/App token matters twice:

- Tags/commits created with the default `GITHUB_TOKEN` do **not** trigger the
  tag-triggered publish workflow (GitHub platform rule) — the release would
  tag and then nothing ships.
- Branch protection on `main` blocks the bot's bump commit; give a dedicated
  GitHub App a targeted ruleset bypass rather than admin rights.

Also required: the `[tool.semantic_release]` config from
[versioning-and-changelog.md](versioning-and-changelog.md), including the
`uv lock --upgrade-package` build command and committing `uv.lock` with the
bump. Disable git tag signing in CI or the release hangs at tagging
(semantic-release issue #3065).

## release-please (PR-gated)

Maintains a standing Release PR; merging it creates the tag and GitHub
Release, which then fires the tag-triggered publish workflow:

```yaml
# .github/workflows/release-please.yml
name: release-please

on:
  push:
    branches: [main]

permissions: {}

jobs:
  release-please:
    runs-on: ubuntu-latest
    permissions:
      contents: write
      pull-requests: write
    steps:
      - uses: googleapis/release-please-action@27f1e904f8f8f51ba798e71484ab92895a74d0dc # v5.0.4
        with:
          release-type: python
          token: ${{ secrets.RELEASE_BOT_TOKEN }} # so the release PR runs CI and the tag triggers publish
```

Notes:

- `release-type: python` updates `pyproject.toml` (and `CHANGELOG.md`); the
  release PR is the human gate — review the proposed version and edit the
  changelog text there (curated notes beat raw commit scrapes).
- With the default `GITHUB_TOKEN` the release PR's CI waits for someone to click
  *Approve workflows to run*, and the tag never triggers publishing — same platform
  rule as above; use a PAT or App token for an unattended flow.
- release-please does not know about `uv.lock`. Add a small workflow step (or
  a bot job on the release PR) that runs
  `uv lock --upgrade-package <package-name>` and commits the lockfile to the
  release PR branch, so the bump commit and lockfile land together.

## TestPyPI rehearsal

Rehearse the whole pipeline before the first real publish:

1. Register a trusted publisher on <https://test.pypi.org> (separate registry,
   separate "pending publisher" entry; same exact-match rules) with
   environment `testpypi`.
2. Add `workflow_dispatch:` under `on:`, give the production job
   `if: github.event_name == 'push'`, and add this job. Without the two conditions both
   jobs start as soon as the build is done, and the rehearsal rehearses nothing:

```yaml
  publish-testpypi:
    if: github.event_name == 'workflow_dispatch'   # started by hand, never by a tag
    needs: build
    runs-on: ubuntu-latest
    environment: testpypi
    permissions:
      id-token: write
    steps:
      - uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8.0.2
        with:
          name: dist
          path: dist/
      - uses: pypa/gh-action-pypi-publish@7245906fb61fa33a13554f9d5fb856fe61758086 # v1.14.3
        with:
          repository-url: https://test.pypi.org/legacy/
          skip-existing: true # rehearsals repeat a version; never on the production job
```

3. Verify in a clean environment, in two steps. Anyone can register your dependencies'
   names on TestPyPI, so never let one command search both indexes:
   ```bash
   uv pip install <each runtime dependency>     # from real PyPI
   uv pip install --index-url https://test.pypi.org/simple/ --no-deps "<package-name>==<version>"
   ```
   The exact version matters: without it a green import may be the production package.
4. Once green, delete or gate the TestPyPI job; some teams keep it as an
   early-access channel for pushes to main.

TestPyPI projects are isolated from production PyPI and periodically pruned —
never depend on them.

## Refreshing action pins

Pinned SHAs in these recipes were resolved at authoring time (tags in the
trailing comments). To bump a pin:

```bash
gh api repos/actions/checkout/commits/v7.0.1 --jq .sha
```

Update the SHA and the comment together — a comment that lies about the SHA is
worse than no comment. Automated pin updates (Dependabot/Renovate for actions)
are the python-supply-chain skill's territory.
