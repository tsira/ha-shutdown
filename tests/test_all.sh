#!/bin/sh
set -eu

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"

chmod +x "$ROOT_DIR/scripts/install-hooks.sh" "$ROOT_DIR/.githooks/pre-commit"

fail() { echo "FAIL: $1" >&2; exit 1; }
pass() { echo "PASS: $1"; }

# --- 1. POSIX syntax checks ---
sh -n "$ROOT_DIR/scripts/install-hooks.sh"
sh -n "$ROOT_DIR/.githooks/pre-commit"
sh -n "$ROOT_DIR/tests/test_all.sh"
pass "POSIX sh -n syntax checks"

# --- 2. shellcheck (when available) ---
if command -v shellcheck >/dev/null 2>&1; then
  shellcheck -s sh \
    "$ROOT_DIR/scripts/install-hooks.sh" \
    "$ROOT_DIR/.githooks/pre-commit" \
    "$ROOT_DIR/tests/test_all.sh"
  pass "shellcheck clean (0 warnings)"
fi

# --- 3. yamllint --strict (when available) ---
if command -v yamllint >/dev/null 2>&1; then
  yamllint --strict -c "$ROOT_DIR/.yamllint.yml" \
    "$ROOT_DIR/custom_components/ha_shutdown/services.yaml" \
    "$ROOT_DIR/.pre-commit-config.yaml" \
    "$ROOT_DIR/.github/dependabot.yml" \
    "$ROOT_DIR/.github/release-drafter.yml" \
    "$ROOT_DIR/.github/ISSUE_TEMPLATE" \
    "$ROOT_DIR/.github/workflows"
  pass "yamllint --strict clean (0 errors, 0 warnings)"
fi

# --- 3b. JSON validation with jq (when available) ---
if command -v jq >/dev/null 2>&1; then
  for jf in \
    "$ROOT_DIR/hacs.json" \
    "$ROOT_DIR/custom_components/ha_shutdown/manifest.json" \
    "$ROOT_DIR/custom_components/ha_shutdown/strings.json" \
    "$ROOT_DIR/custom_components/ha_shutdown/translations/en.json"; do
    jq empty "$jf"
  done
  pass "jq JSON validation clean"
fi

# --- 4. Python unit tests ---
(cd "$ROOT_DIR" && PYTHONPATH=".:tests/python" python3 -m unittest discover -s tests/python -q)
pass "Python unit tests (state machine, SSH client, HACS/hassfest metadata)"

# --- 5. actionlint & zizmor (when available) ---
if command -v actionlint >/dev/null 2>&1; then
  (cd "$ROOT_DIR" && actionlint)
  pass "actionlint clean (0 warnings)"
fi
if command -v zizmor >/dev/null 2>&1; then
  (cd "$ROOT_DIR" && zizmor --no-online-audits . >/dev/null)
  pass "zizmor security audit clean (0 findings across workflows, dependabot & pre-commit)"
fi

# --- 6. gitleaks (when available) ---
if command -v gitleaks >/dev/null 2>&1; then
  gitleaks detect --source "$ROOT_DIR" --no-banner --redact >/dev/null
  pass "gitleaks clean (0 secrets)"
fi

# --- 7. PII & private-network leak check (public repo guard) ---
# Generic patterns only. Personal patterns (your LAN, names, employer) belong in the
# gitignored .pii-patterns.local file, one extended regex per line, so the guard itself
# never publishes what it protects.
PII_PATTERN='192\.168\.[0-9]+\.[0-9]+|10\.[0-9]+\.[0-9]+\.[0-9]+|172\.(1[6-9]|2[0-9]|3[01])\.[0-9]+\.[0-9]+|BEGIN (OPENSSH|RSA|EC|DSA) PRIVATE KEY|ssh-(ed25519|rsa) AAAA[A-Za-z0-9+/=]{40,}'
if [ -f "$ROOT_DIR/.pii-patterns.local" ]; then
  LOCAL_PATTERNS="$(grep -vE '^\s*(#|$)' "$ROOT_DIR/.pii-patterns.local" | paste -sd '|' -)"
  if [ -n "$LOCAL_PATTERNS" ]; then
    PII_PATTERN="$PII_PATTERN|$LOCAL_PATTERNS"
  fi
fi
LEAKS="$(grep -rnE "($PII_PATTERN)" \
  --exclude-dir=__pycache__ \
  "$ROOT_DIR/README.md" \
  "$ROOT_DIR/RUNBOOK.md" \
  "$ROOT_DIR/PUBLISHING.md" \
  "$ROOT_DIR/SECURITY.md" \
  "$ROOT_DIR/hacs.json" \
  "$ROOT_DIR/pyproject.toml" \
  "$ROOT_DIR/custom_components" \
  "$ROOT_DIR/scripts" \
  "$ROOT_DIR/.githooks" \
  "$ROOT_DIR/.pre-commit-config.yaml" \
  "$ROOT_DIR/.gitignore" \
  "$ROOT_DIR/.github" 2>/dev/null || true)"
if [ -n "$LEAKS" ]; then
  echo "$LEAKS" >&2
  fail "Potential PII or private LAN data found in repo files"
fi
pass "PII / private-network leak check clean"
