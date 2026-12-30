#!/usr/bin/env bash
# Run every dependency-light repository check used by CI.
# --workspace checks a personalized source clone instead: its structure, links,
# manifests and health. It skips the product's own test suites, which assert the
# untouched template and would fail as soon as setup fills it in.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$ROOT"
source "$ROOT/scripts/python-env.sh"

COMPONENT_CHECK_ARGS=(check)
WORKSPACE=false
if [[ ${1:-} == "--workspace" ]]; then
  COMPONENT_CHECK_ARGS+=(--allow-extensible)
  WORKSPACE=true
  shift
fi
if (( $# )); then
  echo "Usage: bash scripts/validate-all.sh [--workspace]" >&2
  exit 2
fi

if [[ $WORKSPACE == true ]]; then
  "$BASH" scripts/contextos.sh workspace show >/dev/null
  # doctor's JSON lists passing checks too, so print it only when it fails.
  if ! doctor_report=$("$BASH" scripts/contextos.sh doctor); then
    printf '%s\n' "$doctor_report" >&2
    exit 1
  fi
fi

bash scripts/validate-skills.sh
bash scripts/check-links.sh
bash scripts/check-doc-reachability.sh
if [[ $WORKSPACE == false ]]; then
  bash tests/test-portability.sh
  bash tests/test-hooks.sh
fi

while IFS= read -r -d '' script; do
  bash -n "$script"
done < <(find .claude/hooks scripts tests -name '*.sh' -print0)

if [[ $WORKSPACE == false ]]; then
  "$CONTEXTOS_PYTHON_CMD" -m unittest discover -s tests -p 'test_*.py'
fi
"$CONTEXTOS_PYTHON_CMD" scripts/integrations.py check
"$CONTEXTOS_PYTHON_CMD" scripts/component-manifests.py "${COMPONENT_CHECK_ARGS[@]}"
"$CONTEXTOS_PYTHON_CMD" scripts/bundle-locks.py check
"$CONTEXTOS_PYTHON_CMD" scripts/runtime-manifests.py check
"$CONTEXTOS_PYTHON_CMD" scripts/workspace-config.py check

"$CONTEXTOS_PYTHON_CMD" - <<'PY'
import json
from pathlib import Path

paths = [
    Path(".claude/settings.json"),
    Path(".codex/hooks.json"),
    Path("workspace/example.json"),
    Path("docs/templates/workflow-parity.json"),
    Path("docs/templates/setup-payload.json"),
    Path("docs/templates/update-payload.json"),
    Path("docs/templates/end-payload.json"),
    Path("integrations/catalog.json"),
    Path("tests/fixtures/workspace-migrations.json"),
    Path("workspace/schema.json"),
]
paths.extend(sorted(Path("runtimes").glob("*.json")))
for path in paths:
    with path.open(encoding="utf-8") as handle:
        json.load(handle)
print("JSON checks passed")
PY

echo "All validation passed"
