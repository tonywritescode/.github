#!/usr/bin/env bash
# Tests for bao_xai_key.sh. A stub curl, first on PATH, plays GitHub's OIDC
# endpoint and OpenBao and records every call. Nothing touches the network.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
script="${here}/bao_xai_key.sh"
root="$(mktemp -d "${TMPDIR:-/tmp}/bao-xai-key-test.XXXXXX")"
trap 'rm -rf "${root}"' EXIT

# Fake values, distinct enough to grep for.
KEY='fake-xai-key-0123456789'
BAO_TOKEN='fake-bao-token'
JWT='fake-github-jwt'
REQUEST_TOKEN='fake-request-token'
UNREACHABLE='OpenBao (macmini.tailda5d45.ts.net) is unreachable over the tailnet'

mkdir "${root}/bin"
cat > "${root}/bin/curl" <<'STUB'
#!/usr/bin/env bash
# Logs: argv (what `ps` would show) and calls (URL, then header and body files).
set -euo pipefail
printf '%s\n' "$*" >> "${STUB_DIR}/argv"
out='' url='' sent=''
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -H | --data)
      case "$2" in
        @*) sent="${sent} $(tr '\n' ' ' < "${2#@}")" ;;
        *) sent="${sent} $2" ;;
      esac
      shift 2 ;;
    --max-time | --resolve | -w | -X) shift 2 ;;
    https://*) url="$1"; shift ;;
    *) shift ;;
  esac
done
printf '%s %s\n' "${url}" "${sent}" >> "${STUB_DIR}/calls"
reply() { # <curl exit> <HTTP status> <body>
  if [ "$1" != 0 ]; then
    printf '000'
    echo "curl: ($1) stub failure" >&2
    exit "$1"
  fi
  printf '%s' "$3" > "${out}"
  printf '%s' "$2"
}
case "${url}" in
  https://oidc.test/*) reply "${OIDC_EXIT:-0}" "${OIDC_CODE:-200}" "{\"value\":\"${STUB_JWT}\"}" ;;
  */v1/auth/jwt-github/login)
    reply "${LOGIN_EXIT:-0}" "${LOGIN_CODE:-200}" "{\"auth\":{\"client_token\":\"${STUB_BAO_TOKEN}\"}}" ;;
  */v1/secret/data/ci/grok-review/xai)
    reply "${READ_EXIT:-0}" "${READ_CODE:-200}" "{\"data\":{\"data\":{\"value\":\"${STUB_KEY}\"}}}" ;;
  */v1/auth/token/revoke-self) reply "${REVOKE_EXIT:-0}" "${REVOKE_CODE:-204}" '' ;;
  *) echo "stub curl: unexpected URL ${url}" >&2; exit 99 ;;
esac
STUB
chmod +x "${root}/bin/curl"

failures=0
name=''
dir=''
rc=0

ok() { # <what> <command...>: the command must succeed
  local what="$1"
  shift
  if "$@"; then return 0; fi
  echo "FAIL ${name}: ${what}"
  failures=$((failures + 1))
}
not() { ! "$@"; }
has() { grep -qF -- "$2" "$1"; }

start() { # <case name>
  name="$1"
  dir="${root}/case-$1"
  mkdir -p "${dir}/tmp"
  : > "${dir}/argv"
  : > "${dir}/calls"
  echo "case: ${name}"
}

# run [VAR=value ...] [-- script args]: runs the script with the stub curl.
run() {
  local vars
  vars=(
    "PATH=${root}/bin:${PATH}" "RUNNER_TEMP=${dir}/tmp" "STUB_DIR=${dir}"
    "STUB_KEY=${KEY}" "STUB_BAO_TOKEN=${BAO_TOKEN}" "STUB_JWT=${JWT}"
    "ACTIONS_ID_TOKEN_REQUEST_URL=https://oidc.test/token?v=1"
    "ACTIONS_ID_TOKEN_REQUEST_TOKEN=${REQUEST_TOKEN}"
    "BAO_ROLE=grok-review-ci" "OUT_FILE=${dir}/xai-key" "TOKEN_FILE=${dir}/bao-token"
  )
  while [ $# -gt 0 ] && [ "$1" != -- ]; do
    vars+=("$1")
    shift
  done
  [ $# -eq 0 ] || shift
  rc=0
  env "${vars[@]}" bash "${script}" "$@" > "${dir}/log" 2>&1 || rc=$?
  # These hold in every case.
  grep -vxF "::add-mask::${KEY}" "${dir}/log" > "${dir}/visible" || true
  local secret
  for secret in "${KEY}" "${BAO_TOKEN}" "${JWT}" "${REQUEST_TOKEN}"; do
    ok "no secret in the log" not has "${dir}/visible" "${secret}"
    ok "no secret on a command line" not has "${dir}/argv" "${secret}"
  done
  ok "temp files are removed" test -z "$(ls -A "${dir}/tmp")"
}

failed_with() { # <message>: exit 1, an ::error:: line with the message, no key file
  ok "exit 1 (got ${rc})" test "${rc}" = 1
  ok "::error:: says: $1" grep -qE "^::error::" "${dir}/log"
  ok "error says: $1" has "${dir}/log" "$1"
  ok "no key file" not test -e "${dir}/xai-key"
}
revoked() {
  grep -F '/v1/auth/token/revoke-self' "${dir}/calls" | grep -qF "X-Vault-Token: ${BAO_TOKEN}"
}

start success
run
ok "exit 0 (got ${rc})" test "${rc}" = 0
ok "key file holds the key" test "$(cat "${dir}/xai-key" 2> /dev/null)" = "${KEY}"
ok "key file is mode 600" test -n "$(find "${dir}/xai-key" -perm 600 2> /dev/null)"
ok "the key is masked before anything else is printed" test "$(head -n 1 "${dir}/log")" = "::add-mask::${KEY}"
ok "prints the length" has "${dir}/log" "Read the xAI key from OpenBao (length ${#KEY})"
ok "token revoked" revoked
ok "token file removed" not test -e "${dir}/bao-token"
ok "asks GitHub for the Bao audience" has "${dir}/calls" "https://oidc.test/token?v=1&audience=openbao-macmini"
ok "sends the request token" has "${dir}/calls" "Authorization: bearer ${REQUEST_TOKEN}"
ok "logs in with the role" has "${dir}/calls" '"grok-review-ci"'
ok "logs in with the JWT" has "${dir}/calls" "\"${JWT}\""
ok "three Bao calls, all pinned to the tailnet address" \
  test "$(grep -cF -- '--resolve macmini.tailda5d45.ts.net:8200:100.104.193.55' "${dir}/argv")" = 3

for code in 7 28; do
  start "unreachable-${code}"
  run "LOGIN_EXIT=${code}"
  failed_with "${UNREACHABLE}"
done

start unreachable-at-read
run READ_EXIT=28
failed_with "${UNREACHABLE}"
ok "token revoked" revoked

start tls-failure
run LOGIN_EXIT=60
failed_with "curl exit 60"
ok "not reported as unreachable" not has "${dir}/log" "${UNREACHABLE}"

for code in 400 403; do
  start "login-${code}"
  run "LOGIN_CODE=${code}"
  failed_with "OpenBao refused the login for role grok-review-ci (HTTP ${code})"
  ok "nothing to revoke" not has "${dir}/calls" revoke-self
done

start read-403
run READ_CODE=403
failed_with "OpenBao refused to return secret/data/ci/grok-review/xai (HTTP 403)"
ok "token revoked" revoked
ok "token file removed" not test -e "${dir}/bao-token"

for value in '' '  '; do
  start "empty-value-${#value}"
  run "STUB_KEY=${value}"
  failed_with "is empty or missing"
  ok "token revoked" revoked
done

# ::add-mask:: covers one line, so a second line would be printed in the clear.
start multi-line-value
run 'STUB_KEY=first\nsecond'
failed_with "contains whitespace"
ok "value not printed" not has "${dir}/log" second
ok "token revoked" revoked

start no-id-token-permission
run ACTIONS_ID_TOKEN_REQUEST_URL=
failed_with "id-token: write"
ok "no calls made" not test -s "${dir}/calls"

start github-oidc-failure
run OIDC_CODE=500
failed_with "GitHub did not issue an OIDC token"

start revoke-fails-after-read
run REVOKE_CODE=500
ok "exit 0 (got ${rc})" test "${rc}" = 0
ok "warns" has "${dir}/log" "::warning::"
ok "token kept for the cleanup step" test -s "${dir}/bao-token"

start revoke-subcommand
printf '%s\n' "${BAO_TOKEN}" > "${dir}/bao-token"
run BAO_ROLE= OUT_FILE= ACTIONS_ID_TOKEN_REQUEST_URL= -- revoke
ok "exit 0 (got ${rc})" test "${rc}" = 0
ok "token revoked" revoked
ok "token file removed" not test -e "${dir}/bao-token"

start revoke-subcommand-without-token
run -- revoke
ok "exit 0 (got ${rc})" test "${rc}" = 0
ok "no calls made" not test -s "${dir}/calls"

start revoke-subcommand-unreachable
printf '%s\n' "${BAO_TOKEN}" > "${dir}/bao-token"
run REVOKE_EXIT=7 -- revoke
ok "exit 0 (got ${rc})" test "${rc}" = 0
ok "token file removed" not test -e "${dir}/bao-token"

if [ "${failures}" -gt 0 ]; then
  echo "${failures} check(s) failed"
  exit 1
fi
echo "all passed"
