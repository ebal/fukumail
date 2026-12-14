#!/bin/bash
#
# Take the README screenshots from made-up demo data. Everything runs in containers.
#
#   scripts/screenshots.sh            all screenshots into docs/screenshots/
#   scripts/screenshots.sh inbox dark  only the named ones (see tests/e2e/screenshots.py)
#
# It starts a fresh end-to-end stack, fills it with tests/e2e/demo.py (no real mail,
# people or addresses), takes desktop and iPhone 14 pictures with Playwright, shrinks
# the PNGs and removes the stack again.
#
# Exit codes: 0 done, 3 Docker missing, 7 stack did not start, 8 demo data failed,
#             9 screenshots failed, 10 compressing failed.

set -e -u -o pipefail

readonly E_DOCKER=3 E_STACK=7 E_DEMO=8 E_SHOTS=9 E_PNG=10
readonly PY_IMAGE="python:3.13-slim"
readonly PW_VERSION="1.49.1"
readonly PW_IMAGE="mcr.microsoft.com/playwright/python:v${PW_VERSION}-noble"
readonly PROJECT="fukumail-shots"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)" || exit 1
readonly ROOT
readonly COMPOSE="${ROOT}/tests/e2e/compose.yml"
readonly OUT="${ROOT}/docs/screenshots"

log() { printf '\n\033[1;35m==> %s\033[0m\n' "$*"; }
die() { printf 'error: %s\n' "$2" >&2; exit "$1"; }

stack() { docker compose -p "${PROJECT}" -f "${COMPOSE}" "$@"; }

# shellcheck disable=SC2329  # called by the EXIT trap
down() { stack down -v --remove-orphans >/dev/null 2>&1 || true; }

command -v docker >/dev/null 2>&1 || die "${E_DOCKER}" "docker is not installed"
docker info >/dev/null 2>&1 || die "${E_DOCKER}" "docker is not running or not reachable"

only="${*:-}"
mkdir -p "${OUT}"
work="$(mktemp -d)"
trap 'down; rm -rf "${work}"' EXIT

log "Start a fresh stack"
down
stack build -q || die "${E_STACK}" "could not build the stack"
stack up -d --wait --wait-timeout 240 || { stack logs --tail 50 >&2; die "${E_STACK}" "the stack did not start"; }
fukumail="$(stack ps -q fukumail)"
network="$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}' "${fukumail}")"

log "Fill it with demo data"
docker run --rm --network "${network}" -v "${ROOT}/tests/e2e:/e2e:ro" "${PY_IMAGE}" python /e2e/demo.py \
  || die "${E_DEMO}" "demo data failed"

log "Take the screenshots"
docker run --rm --network "container:${fukumail}" -e "ONLY=${only// /,}" -e "OWNER=$(id -u):$(id -g)" \
  -v "${ROOT}/tests/e2e:/e2e:ro" -v "${work}:/out" "${PW_IMAGE}" \
  sh -c "pip install -q --break-system-packages playwright==${PW_VERSION} >/dev/null 2>&1 && python3 /e2e/screenshots.py; rc=\$?; chown -R \"\${OWNER}\" /out; exit \$rc" \
  || die "${E_SHOTS}" "screenshots failed"

log "Shrink the PNGs into docs/screenshots"
docker run --rm -e "OWNER=$(id -u):$(id -g)" -v "${work}:/in:ro" -v "${OUT}:/out" "${PY_IMAGE}" sh -c '
  apt-get update -qq >/dev/null && apt-get install -y -qq pngquant >/dev/null || exit 1
  for f in /in/*.png; do
    pngquant --force --strip --speed 1 --quality 80-98 --output "/out/${f##*/}" "$f" || cp "$f" /out/
    echo "${f##*/}: $(( $(stat -c %s "$f") / 1024 )) KB -> $(( $(stat -c %s "/out/${f##*/}") / 1024 )) KB"
  done
  chown -R "${OWNER}" /out' || die "${E_PNG}" "compressing failed"

log "Done: ${OUT}"
