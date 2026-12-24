#!/bin/bash
#
# Run FukuMail's checks. Everything runs in containers: the host needs only Docker.
#
#   scripts/test.sh            lint + unit tests + end-to-end tests
#   scripts/test.sh lint       ruff, syntax of every Python and JavaScript file, shellcheck on every script
#   scripts/test.sh unit       pytest on tests/unit inside the FukuMail image
#   scripts/test.sh e2e        GreenMail + FukuMail stack, seeded, checked over HTTP
#   scripts/test.sh browser    Playwright: the UI in a real browser, nine checks
#   scripts/test.sh upgrade    the last release fills a stack; this tree must start on its data
#
# Exit codes: 0 all passed, 2 bad usage, 3 Docker missing, 4 lint failed,
#             5 unit tests failed, 6 end-to-end tests failed, 7 stack did not start,
#             8 browser checks failed, 9 upgrade check failed.

set -e -u -o pipefail

readonly E_USAGE=2 E_DOCKER=3 E_LINT=4 E_UNIT=5 E_E2E=6 E_STACK=7 E_BROWSER=8 E_UPGRADE=9
readonly NODE_IMAGE="node:22-alpine"
readonly PY_IMAGE="python:3.15-slim"
readonly SHELLCHECK_IMAGE="koalaman/shellcheck:stable"
readonly RUFF_IMAGE="ghcr.io/astral-sh/ruff:0.14.8"
readonly UNIT_IMAGE="fukumail:test"
readonly PW_VERSION="1.49.1"
readonly PW_IMAGE="mcr.microsoft.com/playwright/python:v${PW_VERSION}-noble"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)" || exit "${E_USAGE}"
readonly ROOT
readonly E2E_COMPOSE="${ROOT}/tests/e2e/compose.yml"
readonly UPGRADE_COMPOSE="${ROOT}/tests/e2e/upgrade.yml"

log() { printf '\n\033[1;35m==> %s\033[0m\n' "$*"; }
die() { printf 'error: %s\n' "$2" >&2; exit "$1"; }

usage() {
  sed -n '3,14p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

need_docker() {
  command -v docker >/dev/null 2>&1 || die "${E_DOCKER}" "docker is not installed"
  docker info >/dev/null 2>&1 || die "${E_DOCKER}" "docker is not running or not reachable"
}

run_lint() {
  log "Python syntax"
  docker run --rm -i -v "${ROOT}/app:/src:ro" -e PYTHONDONTWRITEBYTECODE=1 "${PY_IMAGE}" python - <<'PY' || return "${E_LINT}"
import ast, pathlib, sys
bad = 0
for p in sorted(pathlib.Path("/src").rglob("*.py")):
    try:
        ast.parse(p.read_text(encoding="utf-8"), str(p))
    except SyntaxError as e:
        print(f"{p}: {e}")
        bad += 1
print("python: ok" if not bad else f"python: {bad} file(s) with errors")
sys.exit(1 if bad else 0)
PY
  log "ruff (pyproject.toml)"
  docker run --rm -v "${ROOT}:/src:ro" -w /src "${RUFF_IMAGE}" check --no-cache app tests examples || return "${E_LINT}"
  log "JavaScript syntax"
  docker run --rm -v "${ROOT}/app:/src:ro" "${NODE_IMAGE}" sh -c '
    rc=0
    for f in /src/static/js/*.js /src/plugins/*/plugin.js; do
      node --experimental-default-type=module --check "$f" || rc=1
    done
    [ "$rc" -eq 0 ] && echo "javascript: ok"
    exit "$rc"' || return "${E_LINT}"
  log "shellcheck"
  # Every script, not just this one. The image has no shell, so the names are listed here.
  local scripts=() f
  for f in "${ROOT}"/scripts/*.sh; do scripts+=("/mnt/${f##*/}"); done
  docker run --rm -v "${ROOT}/scripts:/mnt:ro" "${SHELLCHECK_IMAGE}" "${scripts[@]}" || return "${E_LINT}"
  echo "shellcheck: ok (${#scripts[@]} scripts)"
}

run_unit() {
  log "Building the image for unit tests"
  docker build -q -t "${UNIT_IMAGE}" "${ROOT}" >/dev/null || return "${E_UNIT}"
  log "pytest tests/unit"
  # As root: the image runs as 1000:1000, and pip (which the image leaves out) and pytest
  # are installed for this run only. /tmp, where each test makes its database, is in memory:
  # on a slow disk that makes the run several times faster.
  docker run --rm \
    --tmpfs /tmp:rw,exec,size=1g \
    -v "${ROOT}/tests:/tests:ro" \
    -e FUKUMAIL_APP=/app -e PYTHONDONTWRITEBYTECODE=1 \
    -e FUKUMAIL_DATA=/tmp -e FUKUMAIL_CONFIG=/tmp/none.yaml \
    --workdir /tmp \
    --user 0:0 \
    "${UNIT_IMAGE}" sh -c 'python -m ensurepip >/dev/null 2>&1 && python -m pip install -q pytest >/dev/null 2>&1 && python -m pytest -q -p no:cacheprovider /tests/unit' \
    || return "${E_UNIT}"
}

# shellcheck disable=SC2329  # called by the EXIT trap set in ensure_stack
e2e_down() {
  docker compose -f "${E2E_COMPOSE}" down -v --remove-orphans >/dev/null 2>&1 || true
}

# The stack the e2e and browser stages share; STACK_NETWORK names it for the test runs.
stack_network() {
  # shellcheck disable=SC2016  # a Go template for docker, not a shell expansion
  docker compose -f "${E2E_COMPOSE}" ps -q fukumail | xargs docker inspect \
    --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}'
}

ensure_stack() {
  # Only a stage that starts the stack tears it down: lint and unit leave alone a stack
  # another run is using.
  trap e2e_down EXIT
  docker compose -f "${E2E_COMPOSE}" build -q || return "${E_STACK}"
  docker compose -f "${E2E_COMPOSE}" up -d --wait --wait-timeout 180 \
    || { docker compose -f "${E2E_COMPOSE}" logs --tail 50 >&2; return "${E_STACK}"; }
  local network
  network="$(stack_network)"
  [[ -n "${network}" ]] || return "${E_STACK}"
  STACK_NETWORK="${network}"
}

run_e2e() {
  log "Starting GreenMail, Dovecot, Radicale, a feed site + FukuMail"
  e2e_down   # a stack left from an earlier run would be seeded twice
  ensure_stack || return "${E_STACK}"
  log "Seeding mail and checking the API"
  docker run --rm --network "${STACK_NETWORK}" -e GITHUB_ACTIONS -v "${ROOT}/tests/e2e:/e2e:ro" "${PY_IMAGE}" \
    sh -c 'python /e2e/seed.py && python /e2e/check_api.py http://fukumail:8780' \
    || { docker compose -f "${E2E_COMPOSE}" logs --tail 80 fukumail >&2; return "${E_E2E}"; }
}

# shellcheck disable=SC2329  # called by the EXIT trap set in run_upgrade
upgrade_down() {
  docker compose -f "${E2E_COMPOSE}" -f "${UPGRADE_COMPOSE}" down -v --remove-orphans >/dev/null 2>&1 || true
}

# The last release (the newest tag) fills a stack's data; then this tree starts on the same
# data, and upgrade_check.py checks that sessions, tags, tokens and stored passwords survived.
run_upgrade() {
  local prev state
  prev="$(git -C "${ROOT}" describe --tags --abbrev=0 2>/dev/null)" || {
    log "Upgrade check skipped: no release tag in this checkout"; return 0; }
  log "Upgrade check: ${prev} fills the data, this tree starts on it"
  e2e_down
  upgrade_down
  trap upgrade_down EXIT
  git -C "${ROOT}" archive "${prev}" | docker build -q -t fukumail:upgrade-from - >/dev/null || return "${E_STACK}"
  docker compose -f "${E2E_COMPOSE}" build -q || return "${E_STACK}"
  UPGRADE_IMAGE=fukumail:upgrade-from docker compose -f "${E2E_COMPOSE}" -f "${UPGRADE_COMPOSE}" up -d --no-build \
    --wait --wait-timeout 180 || { docker compose -f "${E2E_COMPOSE}" logs --tail 50 >&2; return "${E_STACK}"; }
  STACK_NETWORK="$(stack_network)"
  state="$(mktemp -d)"
  docker run --rm --network "${STACK_NETWORK}" -v "${ROOT}/tests/e2e:/e2e:ro" "${PY_IMAGE}" python /e2e/seed.py >/dev/null \
    || { rm -rf "${state}"; return "${E_STACK}"; }
  local rc=0
  docker run --rm --user "$(id -u):$(id -g)" --network "${STACK_NETWORK}" -v "${ROOT}/tests/e2e:/e2e:ro" -v "${state}:/state" \
    "${PY_IMAGE}" python /e2e/upgrade_check.py before || rc="${E_UPGRADE}"
  if [[ "${rc}" -eq 0 ]]; then
    log "Starting this tree on ${prev}'s data"
    docker compose -f "${E2E_COMPOSE}" -f "${UPGRADE_COMPOSE}" up -d --no-build --wait --wait-timeout 180 fukumail \
      || { docker compose -f "${E2E_COMPOSE}" logs --tail 80 fukumail >&2; rc="${E_UPGRADE}"; }
  fi
  if [[ "${rc}" -eq 0 ]]; then    # the container must now run this tree's image, not the release's
    local running wanted
    running="$(docker inspect --format '{{.Image}}' "$(docker compose -f "${E2E_COMPOSE}" ps -q fukumail)")"
    wanted="$(docker image inspect --format '{{.Id}}' fukumail:e2e)"
    [[ "${running}" == "${wanted}" ]] || { echo "FAIL the upgraded container runs ${running}, not ${wanted}" >&2; rc="${E_UPGRADE}"; }
  fi
  if [[ "${rc}" -eq 0 ]]; then
    docker run --rm --user "$(id -u):$(id -g)" --network "${STACK_NETWORK}" -v "${ROOT}/tests/e2e:/e2e:ro" -v "${state}:/state" \
      "${PY_IMAGE}" python /e2e/upgrade_check.py after || rc="${E_UPGRADE}"
  fi
  rm -rf "${state}"
  return "${rc}"
}

run_browser() {
  log "Browser checks (Playwright against a fresh seeded stack)"
  e2e_down   # demo.py is not idempotent: the browser stage always gets a fresh stack
  ensure_stack || return "${E_STACK}"
  log "Filling the stack with demo data"
  docker run --rm --network "${STACK_NETWORK}" -v "${ROOT}/tests/e2e:/e2e:ro" "${PY_IMAGE}" \
    python /e2e/demo.py || return "${E_STACK}"
  log "Running the browser checks"
  docker run --rm --network "${STACK_NETWORK}" -e "ONLY=${ONLY:-}" \
    -v "${ROOT}/tests/e2e:/e2e:ro" "${PW_IMAGE}" \
    sh -c "pip install -q --break-system-packages playwright==${PW_VERSION} >/dev/null 2>&1 \
           && python3 /e2e/browser_checks.py" \
    || return "${E_BROWSER}"
}

main() {
  local what="${1:-all}"
  case "${what}" in
    -h|--help|help) usage; exit 0 ;;
    lint|unit|e2e|browser|upgrade|all) ;;
    *) usage >&2; exit "${E_USAGE}" ;;
  esac
  need_docker
  local rc=0
  if [[ "${what}" == "lint" || "${what}" == "all" ]]; then run_lint || rc=$?; fi
  if [[ "${rc}" -eq 0 && ( "${what}" == "unit" || "${what}" == "all" ) ]]; then run_unit || rc=$?; fi
  if [[ "${rc}" -eq 0 && ( "${what}" == "e2e" || "${what}" == "all" ) ]]; then run_e2e || rc=$?; fi
  if [[ "${rc}" -eq 0 && ( "${what}" == "browser" || "${what}" == "all" ) ]]; then run_browser || rc=$?; fi
  if [[ "${rc}" -eq 0 && ( "${what}" == "upgrade" || "${what}" == "all" ) ]]; then run_upgrade || rc=$?; fi
  if [[ "${rc}" -eq 0 ]]; then log "All checks passed"; else printf '\nFAILED (exit %d)\n' "${rc}" >&2; fi
  exit "${rc}"
}

main "$@"
