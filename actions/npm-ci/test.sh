#!/usr/bin/env bash
# Exercises npm-ci.sh as a self-hosted runner would: miss, set-aside, hit, key change.
set -euo pipefail

script="$(cd "$(dirname "$0")" && pwd)/npm-ci.sh"
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT

export RUNNER_ENVIRONMENT=self-hosted RUNNER_NAME=test-runner GITHUB_REPOSITORY=org/repo
export NPM_CI_CACHE_DIR="${work}/cache"

fail() { echo "FAIL: $*" >&2; exit 1; }

mkdir -p "${work}/repo/client"
cd "${work}/repo"
for dir in . client; do
  (cd "${dir}" && npm init -y >/dev/null && npm install --package-lock-only --no-audit --no-fund is-number@7.0.0 >/dev/null)
done

# 1. First install misses and saves its key.
out="$(bash "${script}" install . --no-audit --no-fund)"
grep -q "running npm ci" <<<"${out}" || fail "first install should miss: ${out}"
[ -f node_modules/is-number/package.json ] || fail "npm ci did not install"
[ -f node_modules/.npm-ci-key ] || fail "key not written"
bash "${script}" install client --no-audit --no-fund >/dev/null

# 2. Set aside before checkout: both directories move into their slots.
bash "${script}" set-aside . client
[ ! -e node_modules ] || fail "root node_modules not set aside"
[ ! -e client/node_modules ] || fail "client node_modules not set aside"
[ -d "${NPM_CI_CACHE_DIR}/slots/org/repo/test-runner/root" ] || fail "root slot missing"
[ -d "${NPM_CI_CACHE_DIR}/slots/org/repo/test-runner/client" ] || fail "client slot missing"

# 3. Same inputs: reused, no npm ci.
out="$(bash "${script}" install . --no-audit --no-fund)"
grep -q "Reused" <<<"${out}" || fail "second install should reuse: ${out}"
[ -f node_modules/is-number/package.json ] || fail "reused node_modules incomplete"
out="$(bash "${script}" install client --no-audit --no-fund)"
grep -q "Reused" <<<"${out}" || fail "client should reuse: ${out}"

# 4. Different npm arguments: miss.
bash "${script}" set-aside .
out="$(bash "${script}" install . --no-audit --no-fund --ignore-scripts)"
grep -q "running npm ci" <<<"${out}" || fail "changed args should miss: ${out}"

# 5. Lockfile change: miss.
bash "${script}" set-aside .
npm install --package-lock-only --no-audit --no-fund is-number@6.0.0 >/dev/null
out="$(bash "${script}" install . --no-audit --no-fund --ignore-scripts)"
grep -q "running npm ci" <<<"${out}" || fail "lockfile change should miss: ${out}"

# 6. Another repository on the same runner never sees this slot.
bash "${script}" set-aside .
out="$(GITHUB_REPOSITORY=org/other bash "${script}" install . --no-audit --no-fund --ignore-scripts)"
grep -q "running npm ci" <<<"${out}" || fail "other repo must not reuse: ${out}"

# 7. GitHub-hosted: plain npm ci, nothing saved.
rm -rf node_modules
out="$(RUNNER_ENVIRONMENT=github-hosted bash "${script}" install . --no-audit --no-fund)"
grep -q "Reused\|running npm ci" <<<"${out}" && fail "github-hosted should run plain npm ci: ${out}"
[ ! -f node_modules/.npm-ci-key ] || fail "github-hosted must not write a key"
RUNNER_ENVIRONMENT=github-hosted bash "${script}" set-aside .
[ -d node_modules ] || fail "github-hosted set-aside must do nothing"

echo "npm-ci.sh: all checks passed"
