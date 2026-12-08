#!/usr/bin/env bash
# Read the xAI key from OpenBao over the tailnet, using the job's GitHub OIDC token.
# Run by .github/workflows/reusable-grok-pr-review.yml.
#
#   bao_xai_key.sh          write the key to OUT_FILE, then revoke the Bao token
#   bao_xai_key.sh revoke   revoke the token left in TOKEN_FILE, if any; always exits 0
#
# Tokens, the key and responses stay in private files: never on a command line, and
# never printed, except the key in the ::add-mask:: line that hides it from the log.
set -euo pipefail
umask 077

BAO_HOST="${BAO_HOST:-macmini.tailda5d45.ts.net}"
BAO_IP="${BAO_IP:-100.104.193.55}"
BAO_AUDIENCE="${BAO_AUDIENCE:-openbao-macmini}"
BAO_KEY_PATH="${BAO_KEY_PATH:-secret/data/ci/grok-review/xai}"
BAO_KEY_FIELD="${BAO_KEY_FIELD:-value}"
work=''

die() {
  echo "::error::$1"
  exit 1
}

# bao <response file> <API path> [curl args]: prints the HTTP status only.
# --resolve keeps the certificate's hostname while pinning the tailnet address.
bao() {
  local out="$1" path="$2"
  shift 2
  curl -sS --max-time 20 --resolve "${BAO_HOST}:8200:${BAO_IP}" \
    -o "${work}/${out}" -w '%{http_code}' "$@" "https://${BAO_HOST}:8200/v1/${path}"
}

# no_response <curl exit code>
no_response() {
  case "$1" in
    7 | 28) die "OpenBao (${BAO_HOST}) is unreachable over the tailnet (curl exit $1)" ;;
    *) die "the request to OpenBao (${BAO_HOST}) failed (curl exit $1)" ;;
  esac
}

# Revoke the token in TOKEN_FILE. The file is kept when that fails, so the
# workflow's cleanup step can try again.
revoke_token() {
  local code
  [[ -s "${TOKEN_FILE}" ]] || return 0
  { printf 'X-Vault-Token: ' && cat "${TOKEN_FILE}"; } > "${work}/revoke-header" || return 0
  code="$(bao revoke.json auth/token/revoke-self -X POST -H "@${work}/revoke-header")" || code=none
  if [[ "${code}" == 204 ]]; then
    rm -f "${TOKEN_FILE}"
    echo "Revoked the OpenBao token"
  else
    echo "::warning::could not revoke the OpenBao token (HTTP ${code}); it expires on its own"
  fi
}

make_work_dir() {
  work="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/bao-xai-key.XXXXXX")"
}

if [[ "${1:-}" == revoke ]]; then
  set +e
  [[ -n "${TOKEN_FILE:-}" && -e "${TOKEN_FILE}" ]] || exit 0
  trap 'rm -rf "${work}" "${TOKEN_FILE}"; exit 0' EXIT
  make_work_dir && revoke_token
  exit 0
fi
[[ $# -eq 0 ]] || die "unknown argument: $1"

for name in BAO_ROLE OUT_FILE TOKEN_FILE; do
  [[ -n "${!name:-}" ]] || die "${name} is not set"
done
if [[ -z "${ACTIONS_ID_TOKEN_REQUEST_URL:-}" || -z "${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-}" ]]; then
  die "no GitHub OIDC endpoint: the calling workflow must grant id-token: write"
fi
export BAO_ROLE BAO_KEY_FIELD

finish() {
  local rc=$?
  trap - EXIT
  set +e
  # Still set only when the script stopped between login and revoke.
  [[ -z "${revoke_on_exit}" ]] || revoke_token
  rm -rf "${work}"
  exit "${rc}"
}
revoke_on_exit=''
make_work_dir
trap finish EXIT
# umask does not change the mode of a file that already exists.
rm -f "${OUT_FILE}" "${TOKEN_FILE}"

printf 'Authorization: bearer %s\n' "${ACTIONS_ID_TOKEN_REQUEST_TOKEN}" > "${work}/github-header"
code="$(curl -sS --max-time 20 -H "@${work}/github-header" -o "${work}/oidc.json" -w '%{http_code}' \
  "${ACTIONS_ID_TOKEN_REQUEST_URL}&audience=${BAO_AUDIENCE}")" \
  || die "GitHub did not issue an OIDC token (curl exit $?)"
[[ "${code}" == 200 ]] || die "GitHub did not issue an OIDC token (HTTP ${code})"
# jq's own errors can quote the input, so they are dropped here and below.
jq -e '{role: env.BAO_ROLE, jwt: (.value | strings | select(length > 0))}' \
  "${work}/oidc.json" > "${work}/login-body.json" 2>/dev/null || die "GitHub returned no OIDC token"

code="$(bao login.json auth/jwt-github/login -H 'Content-Type: application/json' --data "@${work}/login-body.json")" \
  || no_response $?
[[ "${code}" == 200 ]] || die "OpenBao refused the login for role ${BAO_ROLE} (HTTP ${code})"
revoke_on_exit=1
jq -er '.auth.client_token | strings | select(length > 0)' \
  "${work}/login.json" > "${TOKEN_FILE}" 2>/dev/null || die "the OpenBao login returned no token"

{ printf 'X-Vault-Token: ' && cat "${TOKEN_FILE}"; } > "${work}/bao-header"
code="$(bao key.json "${BAO_KEY_PATH}" -H "@${work}/bao-header")" || no_response $?
[[ "${code}" == 200 ]] || die "OpenBao refused to return ${BAO_KEY_PATH} (HTTP ${code})"
key="$(jq -r '.data.data[env.BAO_KEY_FIELD] | strings' "${work}/key.json" 2>/dev/null)" || key=''
[[ "${key}" =~ [^[:space:]] ]] || die "${BAO_KEY_FIELD} at ${BAO_KEY_PATH} in OpenBao is empty or missing"
# ::add-mask:: covers one line, so a second line would not be masked.
[[ ! "${key}" =~ [[:space:]] ]] || die "${BAO_KEY_FIELD} at ${BAO_KEY_PATH} in OpenBao contains whitespace"

echo "::add-mask::${key}"
printf '%s\n' "${key}" > "${OUT_FILE}"
revoke_on_exit=''
revoke_token
echo "Read the xAI key from OpenBao (length ${#key})"
