#!/usr/bin/env bash
# `npm ci` that reuses a self-hosted runner's last node_modules when nothing changed.
#
#   npm-ci.sh set-aside <dir>...           before actions/checkout
#   npm-ci.sh install <dir> [npm ci args]  after actions/checkout
#
# A self-hosted runner runs one job at a time, so each runner keeps the node_modules
# its last job built in a slot outside the workspace:
#
#   set-aside  moves <dir>/node_modules into the slot. actions/checkout runs
#              `git clean -ffdx`, which otherwise spends ~20 s deleting it.
#   install    moves the slot back (a rename, no time) when it was built from the
#              same inputs; otherwise runs the real `npm ci` and saves the key.
#
# The key covers package-lock.json, package.json, the npm ci arguments, the Node and
# npm versions, the OS and CPU, and CACHE_VERSION. It is written into node_modules
# only after `npm ci` succeeds, so an interrupted install never matches.
#
# GitHub-hosted runners, and any job with NPM_CI_NO_REUSE=1, run the plain `npm ci`.
#
# Trust: a later job on the same runner reuses what an earlier job left. Only use
# this on runners that run trusted code (no fork PRs), where a job could already
# write anywhere the runner user can.
set -euo pipefail

CACHE_VERSION=1
KEY_FILE=.npm-ci-key

usage() {
  echo "usage: $0 set-aside <dir>... | install <dir> [npm ci args...]" >&2
  exit 2
}

reuse_enabled() {
  [ "${RUNNER_ENVIRONMENT:-}" = "self-hosted" ] && [ "${NPM_CI_NO_REUSE:-}" != "1" ]
}

root="${NPM_CI_CACHE_DIR:-${HOME}/.cache/npm-ci-reuse}"
trash="${root}/trash"

# The slot for <dir> on this runner, per repository: "." -> root, "a/b" -> a_b.
slot_for() {
  local name
  name="$(printf '%s' "$1" | sed -e 's#^\./##' -e 's#/*$##' -e 's#^\.$#root#' -e 's#^$#root#' -e 's#/#_#g')"
  printf '%s/slots/%s/%s/%s' "${root}" "${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is not set}" \
    "${RUNNER_NAME:?RUNNER_NAME is not set}" "${name}"
}

# Rename into the trash: instant on one filesystem, deleted in the background.
set_aside() {
  if [ -e "$1" ]; then mv "$1" "$(mktemp -d "${trash}/nm.XXXXXX")/"; fi
}

# Unsetting RUNNER_TRACKING_ID keeps the runner from killing the delete when the job
# ends; a later job finishes whatever it leaves.
empty_trash() {
  (env -u RUNNER_TRACKING_ID nohup find "${trash}" -mindepth 1 -maxdepth 1 -exec rm -rf {} + >/dev/null 2>&1 &)
}

[ "$#" -ge 2 ] || usage
mode="$1"
shift

case "${mode}" in
  set-aside)
    reuse_enabled || exit 0
    mkdir -p "${trash}"
    for dir in "$@"; do
      from="${dir%/}/node_modules"
      slot="$(slot_for "${dir}")"
      if [ -d "${from}" ] && [ ! -L "${from}" ]; then
        mkdir -p "$(dirname "${slot}")"
        set_aside "${slot}"
        mv "${from}" "${slot}"
      fi
    done
    ;;

  install)
    dir="$1"
    shift
    if ! reuse_enabled; then
      cd "${dir}"
      exec npm ci "$@"
    fi
    slot="$(slot_for "${dir}")"
    mkdir -p "$(dirname "${slot}")" "${trash}"
    cd "${dir}"

    # shellcheck disable=SC2016 # JavaScript template literals, not shell.
    key="$(CACHE_VERSION="${CACHE_VERSION}" node -e '
      const { createHash } = require("node:crypto");
      const { readFileSync } = require("node:fs");
      const { execSync } = require("node:child_process");
      const h = createHash("sha256");
      h.update(`v${process.env.CACHE_VERSION}\0${process.version}\0${process.platform}-${process.arch}\0`);
      h.update(`npm@${execSync("npm --version").toString().trim()}\0`);
      h.update(`args:${JSON.stringify(process.argv.slice(1))}\0`);
      for (const f of ["package-lock.json", "package.json"]) {
        h.update(`${f}\0`);
        h.update(readFileSync(f));
        h.update("\0");
      }
      process.stdout.write(h.digest("hex"));
    ' -- "$@")"

    # Normally gone already (set aside before checkout); never install over an old one.
    set_aside node_modules

    saved=""
    if [ -f "${slot}/${KEY_FILE}" ]; then saved="$(cat "${slot}/${KEY_FILE}")"; fi

    if [ -n "${saved}" ] && [ "${saved}" = "${key}" ]; then
      mv "${slot}" node_modules
      echo "Reused this runner's node_modules for ${dir} (key ${key:0:12}); npm ci skipped."
    else
      set_aside "${slot}"
      echo "No matching node_modules on this runner for ${dir} (key ${key:0:12}); running npm ci."
      npm ci "$@"
      printf '%s\n' "${key}" > "node_modules/${KEY_FILE}"
    fi
    empty_trash
    ;;

  *) usage ;;
esac
