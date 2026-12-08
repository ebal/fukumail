#!/bin/bash
#
# Pin every Python dependency, with hashes, in app/requirements.lock. The image installs
# only from the lock (pip --require-hashes), so each build gets the same packages.
#
#   scripts/lock.sh            add what app/requirements.txt gained; keep the other pins
#   scripts/lock.sh upgrade    newest versions that app/requirements.txt allows
#
# Then rebuild and run scripts/test.sh before committing the new lock.
# Runs in the same Python image the Dockerfile builds on: the host needs only Docker.
#
# Exit codes: 0 done, 2 bad usage, 3 Docker missing, 4 pip-compile failed.

set -e -u -o pipefail

readonly E_USAGE=2 E_DOCKER=3 E_COMPILE=4
readonly PY_IMAGE="python:3.13-slim"
readonly PIP_TOOLS="pip-tools==7.7.0"

usage() { sed -n '3,12p' "$0" | sed 's/^# \{0,1\}//'; }

main() {
  local mode="${1:-keep}" upgrade=""
  case "${mode}" in
    keep) ;;
    upgrade) upgrade="--upgrade" ;;
    -h|--help|help) usage; exit 0 ;;
    *) usage >&2; exit "${E_USAGE}" ;;
  esac
  command -v docker >/dev/null 2>&1 || { echo "Docker is needed" >&2; exit "${E_DOCKER}"; }

  local root
  root="$(cd "$(dirname "$0")/.." && pwd)"
  docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "${root}/app:/work" -w /work "${PY_IMAGE}" sh -c \
    "pip install -q --disable-pip-version-check --no-warn-script-location '${PIP_TOOLS}' >/dev/null && \
     python -m piptools compile -q --generate-hashes --allow-unsafe --strip-extras ${upgrade} \
       --output-file requirements.lock requirements.txt" \
    || exit "${E_COMPILE}"
  echo "app/requirements.lock: $(grep -c '^[A-Za-z0-9]' "${root}/app/requirements.lock") packages pinned"
}

main "$@"
