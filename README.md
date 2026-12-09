# tonywritescode/.github

Shared GitHub Actions workflows for the **tonywritescode** organization.

## `reusable-grok-pr-review.yml`

Hive-backed Grok review gate for pull requests.

**Required org-wide.** `grok-pr-review-required.yml` calls it on every pull request,
and the org ruleset "Default branch protection" requires that workflow on every
repository's default branch. Repositories need no caller of their own; the per-repo
caller below is only for a repository outside that ruleset. To switch the gate off in
one repository, set its Actions variable `GROK_PR_REVIEW_ENABLED=false`.

**Unchanged PRs are not reviewed twice.** Before calling Grok, the job fingerprints
the PR's own changes: added, removed and context lines, file names, and the
function named in each hunk header, but not line numbers or blob ids. Moving the
same lines elsewhere, or a base change right next to them, gets a fresh review. If the last review of this PR, recorded in the
`grok-review-result` artifact of an earlier run of the same workflow, has the same
fingerprint, the job reuses its result: pass when it was clean, fail with a link
when it reported bugs. Merging the base branch in, an empty commit or a rebase
therefore costs no xAI call. **Re-run** the check to make Grok look again (any run
attempt after the first is always a fresh review).

1. Fetches bounded graph context from `https://hive.tony.codes/api/review-context`
2. Sends that JSON + the PR diff to Grok
3. Posts a PR COMMENT review
4. **Fails the check** when Grok reports bugs

### Caller (add to each repo)

```yaml
# .github/workflows/grok-pr-review.yml
name: Grok PR review

on:
  pull_request:
    branches: [main]
    types: [opened, synchronize, reopened, ready_for_review]

concurrency:
  group: grok-review-${{ github.repository }}-${{ github.event.pull_request.number }}
  cancel-in-progress: true

permissions:
  contents: read
  pull-requests: write
  actions: read
  id-token: write

jobs:
  grok-review:
    uses: tonywritescode/.github/.github/workflows/reusable-grok-pr-review.yml@main
    secrets: inherit
```

See `examples/grok-pr-review.yml` for a ready-to-copy file.

### xAI key (OpenBao)

There is no `XAI_API_KEY` secret. The job joins the tailnet as `tag:ci-review` and
reads the key from OpenBao, using its GitHub OIDC token for both logins, so the caller
must grant `id-token: write`. It needs a Linux runner. Callers that still pass
`XAI_API_KEY` or `GROK_API_KEY` by name must drop them: GitHub rejects undeclared secrets.

### Secrets (org-level recommended)

| Secret | Purpose |
|---|---|
| `HIVE_API_KEY` (or `ARC_REVIEW_KEY`) | Company-scoped Hive key (`Bearer arc_…`) |

Set this as an **organization secret** with visibility **All repositories** (or explicitly include each consumer).

Callers should pass secrets by name (not only `secrets: inherit`) so named `workflow_call` secrets are populated:

```yaml
secrets:
  HIVE_API_KEY: ${{ secrets.HIVE_API_KEY }}
  ARC_REVIEW_KEY: ${{ secrets.ARC_REVIEW_KEY }}
```

### Optional repository variables

| Variable | Effect |
|---|---|
| `GROK_PR_REVIEW_ENABLED=false` | Skip the gate |
| `GROK_PR_REVIEW_ALLOW_WITHOUT_HIVE=true` | Emergency bypass if Hive is down |
| `RUNS_ON` | Override runner JSON (e.g. `'"ubuntu-latest"'`) |
| `GROK_REVIEW_MODEL` | xAI model id (default `grok-4-fast-reasoning`). Each review comment shows the exact cost xAI reported (`usage.cost_in_usd_ticks`) and the token counts. |

### Inputs

| Input | Default | Meaning |
|---|---|---|
| `runs_on` | _(empty)_ | JSON `runs-on` value; see [Runners](#runners) |
| `scripts_ref` | `main` | Ref of this repo for the review scripts. A new review fails unless it is `main` |
| `hive_repository` | _(empty)_ | Hive scope override when GitHub owner ≠ indexed owner (e.g. `tonycodes/gitdocs`) |

## Access

Repositories that call this reusable workflow must allow it under  
**Settings → Actions → General → Access** on `tonywritescode/.github`  
(set to “Accessible from repositories in the `tonywritescode` organization”).

### Hive indexing during the org move

If `GITHUB_REPOSITORY` is `tonywritescode/<name>` and Hive still indexes
`tonycodes/<name>`, the script tries that fallback automatically. You can also
set `with.hive_repository` explicitly. Index the repo under the new owner in Hive
when the move is permanent.

## Available Workflows

### `reusable-ci.yml` — PR Quality Gate

Runs typecheck, lint, and tests in parallel on pull requests.

```yaml
# .github/workflows/ci.yml
name: CI
on:
  pull_request:
    branches: [main]
jobs:
  ci:
    uses: tonywritescode/.github/.github/workflows/reusable-ci.yml@main
    with:
      has_prisma: true
      has_client: true
```

**Inputs:** `runs_on`, `node_version`, `has_prisma`, `has_client`, `has_mcp`

Installs use [`actions/npm-ci`](#actionsnpm-ci--npm-ci-with-reuse-on-self-hosted-runners):
on a self-hosted runner, a job reuses that runner's last `node_modules` when nothing
changed, instead of a fresh `npm ci`.

The root jobs (`quality`, `test`) point the `@tonywritescode` scope (and only that
scope) at GitHub Packages and install in two steps, as in
[GitHub Packages](#github-packages):

1. **Install dependencies** runs `npm ci --ignore-scripts` through `actions/npm-ci`,
   with the job's own `GITHUB_TOKEN` as `NODE_AUTH_TOKEN`.
2. **Run install scripts** runs `npm rebuild && npm run prepare --if-present`
   without the token.

The `client` job takes nothing from GitHub Packages, and its install gets no token.
Every checkout uses `persist-credentials: false`, so the token isn't left in
`.git/config` for a script to read. There is no PAT or secret to pass. This workflow
has no `permissions` block, so it uses the caller's token as it is: a caller that
sets `permissions` must include `packages: read` to install `@tonywritescode/*`.

## Runners

Every reusable workflow takes `runs_on` (JSON). Left empty, it resolves to:

- `vars.RUNS_ON` (org variable, the Mac pool `["self-hosted","tony-mac"]`) for pushes,
  dispatches and pull requests from this repository's own branches;
- `"ubuntu-latest"` for pull requests from forks, which must never reach the
  self-hosted runners. The org's runner group also refuses public repositories.

So callers normally pass nothing. Pass `runs_on` only to override, for example
`'"ubuntu-latest"'`.

The shared CI jobs (`reusable-ci`, `reusable-node-ci`, `reusable-release`,
`reusable-grok-pr-review`) use `vars.CI_RUNNER` instead of `vars.RUNS_ON`, falling
back to `"ubuntu-latest"` (GitHub-hosted Linux) when it is unset. Set the org
variable `CI_RUNNER` to `'["self-hosted","tony-mac"]'` to move them to the Mac, except
`reusable-grok-pr-review`, which fails there: pass it `runs_on: '"ubuntu-latest"'`.
When `CI_RUNNER` is unset, `reusable-grok-pr-review` falls back to `vars.RUNS_ON`
before `"ubuntu-latest"`, so that `RUNS_ON` must name a Linux runner; a repo whose
`RUNS_ON` is the Mac still needs a Linux `CI_RUNNER` or a `runs_on` override.
`reusable-dokku-deploy` and `reusable-python-ci` still use `vars.RUNS_ON` (the Mac).

## Pinning

The org requires every action to be pinned to a full commit SHA with a version
comment (`uses: actions/checkout@<sha> # v4.4.0`); `self-test.yml` enforces it
here. Reusable workflows are exempt from that rule, so callers use
`tonywritescode/.github/.github/workflows/<name>.yml@main` and pick up changes
centrally. The composite action below is an action, so pin it by SHA.

## `actions/npm-ci` — npm ci with reuse on self-hosted runners

```yaml
steps:
  - uses: tonywritescode/.github/actions/npm-ci@<sha> # v1.0.0
    with:
      mode: set-aside        # before actions/checkout
      directories: . client
  - uses: actions/checkout@<sha> # v4.4.0
  - uses: actions/setup-node@<sha> # v4.4.0
  - uses: tonywritescode/.github/actions/npm-ci@<sha> # v1.0.0
    with:
      mode: install          # once per package directory
      directory: client
      args: --no-audit --no-fund
```

- `set-aside` moves `node_modules` out of the workspace before checkout, whose
  `git clean` otherwise spends ~20 s deleting it.
- `install` moves it back (an instant rename) when the lockfile, `package.json`,
  arguments, Node/npm versions and platform match; otherwise runs `npm ci`.
- Reuse is per repository and per runner. GitHub-hosted runners, and jobs with
  `NPM_CI_NO_REUSE=1`, always run the plain `npm ci`.
- Trust: a later job reuses what an earlier job on the same runner left. Use it only
  on runners that run trusted code (no fork PRs).

`setup-node` enables Actions `cache: npm` only on GitHub-hosted runners. Self-hosted
(Mac) skips it — that cache path often downloads ~2GB then fails auth mid-restore.

### `cursor-agent-dispatch.yml` — Cursor cloud agent

Launches a Cursor cloud agent for `issues` opened and for pull requests that are opened as non-drafts or marked ready for review, so calling repositories do not need a polling agent. The workflow is `workflow_call` and reads `github.event` from the caller. Optional input `max_launches_per_hour` defaults to 5.

For every caller, dispatch is off unless the repo variable is set to 'on' (`CURSOR_AGENT_DISPATCH`). GitHub's `==` comparison is case-insensitive, so `On` and `ON` enable dispatch too. Any other value, including an unset variable, stays off. This repository does not set that variable from CI.

The agent runs when the author is `tonycodes`, or the item has the `agent-ok` label. Authors other than `tonycodes` get a plan comment only, with no code changes. It skips forks, bot authors, draft pull requests that were just opened, pull request head branches that start with `cursor/`, API-created issues, bulk-imported issues, items that already have `agent-started`, and repositories that already hit the hourly launch cap. Each launch uses a deterministic id from the repository and the issue or pull request number, so a retry does not start a second agent. On a launch it creates `agent-started` with `--force` if needed and adds it. If the Cursor API call fails, it removes that label so a rerun can try again.

An opened issue from `tonycodes` gets a test-first fix: failing test first, then the change that makes it pass, then a pull request for the normal gates (dev tests, PO after-green review, QA G3). A non-draft pull request from `tonycodes`, including one marked ready for review, gets review comments only. That agent is told not to push. Every prompt forbids deploys, releases, workflow edits, ruleset edits, secret edits, opening issues, and starting further agents.

`CURSOR_API_KEY` is required to launch an agent. Pass it explicitly. The workflow masks the key and sends it only in an `Authorization: Bearer` header. A launch without the key fails. Pin the workflow by the full commit SHA below. That SHA is the commit that contains this dispatcher.

```yaml
name: Cursor Agent

on:
  issues:
    types: [opened]
  pull_request:
    types: [opened, ready_for_review]

permissions:
  contents: read
  issues: write
  pull-requests: write

jobs:
  dispatch:
    uses: tonywritescode/.github/.github/workflows/cursor-agent-dispatch.yml@33d4473de9080f2df50427ce34f2e42c7843763f
    secrets:
      CURSOR_API_KEY: ${{ secrets.CURSOR_API_KEY }}
```

The launch call is `POST https://api.cursor.com/v1/agents`. That is the current Create Agent endpoint in the [Cloud Agents API](https://cursor.com/docs/cloud-agent/api/endpoints). Authentication is the bearer header described in the [Cursor APIs overview](https://cursor.com/docs/api). `POST /v0/agents` is the legacy surface and is not called.

### `reusable-release.yml` — Semantic Versioning

Auto-creates tags and GitHub releases using semantic-release after successful deploy.

```yaml
# .github/workflows/deploy.yml (partial)
jobs:
  release:
    needs: deploy
    uses: tonywritescode/.github/.github/workflows/reusable-release.yml@main
    permissions:
      contents: write
    secrets: inherit
```

## Adding to a New Repo

1. Create `.github/workflows/ci.yml` and `.github/workflows/deploy.yml` (see examples above)
2. Add `.releaserc.json` (copy `releaserc-template.json`)
3. Add `semantic-release` to devDependencies: `npm i -D semantic-release`
4. Use conventional commits: `feat:`, `fix:`, `BREAKING CHANGE:`

## Dokku deploy, Node CI and Python CI

Moved here from the retired `tonywritescode/ci-templates`. `runs_on` follows [Runners](#runners).

Shared reusable GitHub Actions workflows for private repositories under [tonywritescode](https://github.com/tonywritescode). Web apps deploy to Dokku.

| Workflow | Purpose |
| --- | --- |
| [`reusable-dokku-deploy.yml`](.github/workflows/reusable-dokku-deploy.yml) | Push the exact commit being built to a Dokku app over SSH |
| [`reusable-node-ci.yml`](.github/workflows/reusable-node-ci.yml) | Install and test a Node project |
| [`reusable-python-ci.yml`](.github/workflows/reusable-python-ci.yml) | Install and test a Python project |

### Who can call them

These workflows are `workflow_call` only. This repository is public, so any repository can read them, but the org's self-hosted runners only serve private repositories.

Callers use:

```yaml
uses: tonywritescode/.github/.github/workflows/reusable-dokku-deploy.yml@main
```

Pin `@main` to a commit SHA or tag when a caller should stay on a reviewed revision of these workflows. The examples below track `main`.

The called workflow can only reduce the caller's `GITHUB_TOKEN` permissions. For Node CI, Python CI and deploy, give the caller only this, so `GITHUB_TOKEN` can read the code and private packages but can't write to Actions or anything else:

```yaml
permissions:
  contents: read
  packages: read
```

`packages: read` is what installs `@tonywritescode/*` from GitHub Packages. `reusable-node-ci.yml` asks for exactly these two, so a caller of it that leaves `packages: read` out fails before the job starts. Saving the dependency cache does not need `actions: write`; whether a run can save follows the trigger (and `cache-mode`). The deploy and Python CI workflows ask only for `contents: read`.

### Secrets

Set these on **each app repository**, or on that repository's `production` environment. Do not store them in this repository.

| Secret | What it is |
| --- | --- |
| `DOKKU_SSH_KEY` | Private half of that app's deploy key. Ed25519, no passphrase. |
| `DOKKU_KNOWN_HOSTS` | The Dokku server's host key, in `known_hosts` format, after you have checked the fingerprint on the server. |

The deploy job always uses `StrictHostKeyChecking=yes`, a `known_hosts` file containing only that pin, and an empty global known-hosts file. A missing or mismatched pin fails the job before any push.

Capture a candidate pin with `ssh-keyscan -p 22 dokku.example.com`. On the server, compare it to `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`, then store the matching line. For port 22 the line is `dokku.example.com ssh-ed25519 AAAA...`. For any other port it is `[dokku.example.com]:2222 ssh-ed25519 AAAA...`. When the server rotates its host key, deploys fail until you update the secret.

Pass the secrets by name. Environment secrets are visible to this job because the reusable workflow sets `environment` (see below); the caller still has to pass them:

```yaml
secrets:
  DOKKU_SSH_KEY: ${{ secrets.DOKKU_SSH_KEY }}
  DOKKU_KNOWN_HOSTS: ${{ secrets.DOKKU_KNOWN_HOSTS }}
```

### One deploy key per app

Create a new keypair for every Dokku app. Do not copy `DOKKU_SSH_KEY` from one repository to another.

```bash
ssh-keygen -t ed25519 -C "myapp-github-actions" -f ./myapp-github-actions -N ""
cat ./myapp-github-actions.pub | ssh root@dokku.example.com dokku ssh-keys:add myapp-github-actions
```

Store the private file as `DOKKU_SSH_KEY` only in that app's repository. Revoke it with `dokku ssh-keys:remove myapp-github-actions`.

Dokku's `ssh-keys` list is host-wide: any accepted key can push every app on that host. A separate key per app is what makes revocation stop at one app. Name the key after the app so the list shows which repository it belongs to.

### Deploy

`dokku-deploy.yml` checks out the caller commit with full history (`fetch-depth: 0`; Dokku does not build from a shallow clone), loads the deploy key into `ssh-agent`, and runs `git push dokku <sha>:refs/heads/main`. It does not use `dokku git:sync`.

The Dokku deploy branch has to be `main`, or unset so this first push of `main` becomes the deploy branch. If the app or the global default is something else (older hosts default to `master`), the job fails before the push and prints `dokku git:set <app> deploy-branch main`. A push that Dokku accepts without building also fails the job.

A fast-forward push is preferred. If the dokku remote rejects the update as non-fast-forward, the job retries with `git push --force` **to the `dokku` remote only**, and only after the remote URL still matches `ssh://<user>@<host>:<port>/<app>`. It never force-pushes `origin`.

Deploys of the same host and app share the concurrency group `dokku-deploy-<host>-<app>`. A deploy that is already pushing keeps running. A newer waiting deploy replaces an older one that has not started.

### Inputs

| Input | Required | Default | |
| --- | --- | --- | --- |
| `app` | yes | | Dokku app name |
| `dokku_host` | yes | | Hostname or IPv4 address |
| `ssh_user` | no | `dokku` | SSH user |
| `ssh_port` | no | `22` | SSH port |
| `health_url` | no | empty | URL that must return HTTP 200 |
| `environment` | no | `production` | GitHub environment name on the **caller** |
| `runs_on` | no | `"ubuntu-latest"` | JSON runner label, e.g. `["self-hosted","tony-mac"]` |

The caller job that `uses:` this workflow cannot set `environment:` itself. The input is applied on the deploy job here, so required reviewers on the caller's `production` environment pause the deploy until someone approves it. Put the two secrets on that environment when they should exist only for production.

### Health check

After a successful push, a non-empty `health_url` is requested up to 30 times, 5 seconds apart. Each request allows 10 seconds. Only HTTP 200 counts. Redirects are not followed, and the URL cannot carry credentials. The URL is fetched from a GitHub-hosted runner, so it has to be reachable from there. Omit `health_url` when there is nothing public to check.

A failed check fails the job. The new release stays in place. The job does not run a rebuild. The job summary names the app, the SHA, and the health result, and on failure it prints rollback commands:

```bash
ssh -p 22 dokku@dokku.example.com releases myapp
git push ssh://dokku@dokku.example.com:22/myapp <previous-sha>:refs/heads/main
```

Dokku keeps the previous image and has no `ps:rollback` command. Re-running the failed job pushes the same SHA again; roll back by pushing the previous good SHA. If this host has no `releases` command, that second command is the rollback.

### Node CI

`node-ci.yml` checks out the caller, sets up Node, caches npm / Yarn / pnpm download directories, then runs the install and test commands in `working-directory`. The cache does not include `node_modules`.

| Input | Default |
| --- | --- |
| `node-version` | `24` |
| `install-command` | `npm ci --ignore-scripts` |
| `rebuild-command` | `npm rebuild && npm run prepare --if-present` |
| `test-command` | `npm test` |
| `working-directory` | `.` |
| `runs_on` | `"ubuntu-latest"` |

`npm ci` needs `package-lock.json`. For other package managers, override the install and rebuild commands, for example `pnpm install --frozen-lockfile` with `pnpm rebuild`. The commands are shell, and they come from the caller workflow file. An empty `install-command` skips install and rebuild; an empty `rebuild-command` skips only the rebuild. `working-directory` must stay inside the repository.

The cache needs no extra permission. Runs from triggers that GitHub treats as untrusted restore but don't save.

#### GitHub Packages

`@tonywritescode/*` packages (for example `@tonywritescode/auth-express`) install from GitHub Packages; everything else still comes from npmjs. `actions/setup-node` writes an `.npmrc` with `registry-url: https://npm.pkg.github.com` for the `@tonywritescode` scope only. There is no PAT, no org secret and no `secrets:` to pass.

Install runs in two steps, so that no dependency's install script runs while the token is in the environment:

1. **Install dependencies** gets the job's own `GITHUB_TOKEN` as `NODE_AUTH_TOKEN` and runs `install-command` with `NPM_CONFIG_IGNORE_SCRIPTS=true`, which is `--ignore-scripts` for every npm command in it. Keep `install-command` to package installs: it runs with the token. Move anything else, such as `npx prisma generate`, to `rebuild-command` or `test-command`.
2. **Run install scripts** runs `rebuild-command` without the token. The default, `npm rebuild && npm run prepare --if-present`, runs what `npm ci` would have run: every dependency's install scripts and the project's own `preinstall`, `install`, `postinstall` and `prepare`. Two common cases:

```yaml
# Prisma: generate after the install scripts, without the token
# (instead of install-command: npm ci && npx prisma generate).
with:
  install-command: npm ci --ignore-scripts
  rebuild-command: npm rebuild && npm run prepare --if-present && npx prisma generate
```

```yaml
# A second package in client/: install both, then rebuild both.
with:
  install-command: npm ci && npm --prefix client ci
  rebuild-command: >-
    npm rebuild && npm run prepare --if-present &&
    npm --prefix client rebuild && npm --prefix client run prepare --if-present
```

`install-command` runs with `NPM_CONFIG_IGNORE_SCRIPTS=true`, so the plain `npm ci` calls in the second case skip scripts too.

The test step does not get the token either.

For this to work:

1. The calling workflow or job grants `contents: read` and `packages: read`, and nothing more. The workflow requests both, and a reusable workflow cannot get more than its caller grants, so a caller without `packages: read` fails to start, even when it uses no private package.
2. The package's settings (Package settings → Manage Actions access) give the calling repository read access. Tony grants this per repository.
3. The caller pins `uses: tonywritescode/.github/.github/workflows/reusable-node-ci.yml@<sha>` to a commit that includes this change.

### Python CI

`python-ci.yml` is the same shape for Python. The cache covers the pip, Poetry, uv, and pipenv download directories, not virtualenvs.

| Input | Default |
| --- | --- |
| `python-version` | `3.13` |
| `install-command` | `python -m pip install -r requirements.txt` |
| `test-command` | `python -m pytest` |
| `working-directory` | `.` |
| `runs_on` | `"ubuntu-latest"` |

Point `install-command` at the project's real installer (`python -m pip install -e ".[dev]"`, `poetry install`, `uv sync`) and include the test runner in that install. `test-command` defaults to pytest.

### Example caller

Run CI on pull requests and again on the push to `main`. The deploy job `needs` that CI job, so it runs only after tests pass on the commit that is about to ship. A CI job that exists only on `pull_request` is skipped on the main push, and a skipped job does not satisfy `needs`.

```yaml
name: CI

on:
  pull_request:
  push:
    branches: [main]

permissions:
  contents: read
  packages: read

jobs:
  ci:
    uses: tonywritescode/.github/.github/workflows/reusable-node-ci.yml@main
    with:
      node-version: "24"
      install-command: npm ci --ignore-scripts
      rebuild-command: npm rebuild && npm run prepare --if-present
      test-command: npm test
      working-directory: .

  deploy:
    needs: ci
    if: github.event_name == 'push' && github.ref == 'refs/heads/main'
    uses: tonywritescode/.github/.github/workflows/reusable-dokku-deploy.yml@main
    with:
      app: myapp
      dokku_host: dokku.example.com
      ssh_user: dokku
      ssh_port: 22
      health_url: https://myapp.example.com/health
      environment: production
    secrets:
      DOKKU_SSH_KEY: ${{ secrets.DOKKU_SSH_KEY }}
      DOKKU_KNOWN_HOSTS: ${{ secrets.DOKKU_KNOWN_HOSTS }}
```

`runs_on` is optional in every workflow. It is a JSON value passed to `fromJSON()` for the job's `runs-on`, so a single label needs quotes (`'"ubuntu-latest"'`) and a self-hosted runner takes an array (`'["self-hosted","tony-mac"]'`). Leave it out to stay on `ubuntu-latest`.

Swap `node-ci.yml` for `python-ci.yml` and set `python-version`, `install-command`, and `test-command` for a Python app. A monorepo can call either workflow more than once with a different `working-directory`.

In the caller repository, create a `production` environment and add required reviewers when a person should approve the deploy. That approval is the environment protection rule; this repository does not bypass it.
