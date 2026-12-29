#!/usr/bin/env bash
set -euo pipefail

# One-way Codex CLI runner (no herdr / LLM cron polling):
#   1. Branch an isolated git worktree under .work/worktrees/<slug> (codex/<slug>)
#   2. Execute `codex exec` using .tmp/task.md as input (full logs -> .tmp/run.log)
#   3. Print only `git diff --stat` and the `.tmp/report.md` path upon completion

REPO_ROOT="$(git rev-parse --show-toplevel)"
SLUG="${1:-task-$(date +%Y%m%d-%H%M%S)}"
MODE="${CODEX_MODE:-medium}"
MODEL="${CODEX_MODEL:-gpt-6.3-astra}"
BASE_REF="${CODEX_BASE_REF:-HEAD}"
TASK_FILE="${CODEX_TASK_FILE:-${REPO_ROOT}/.tmp/task.md}"

case "${MODE}" in
  medium|high|persistent)
    ;;
  *)
    printf 'Error: unsupported CODEX_MODE=%s (allowed: medium, high, persistent; xhigh/max/fast disallowed)\n' "${MODE}" >&2
    exit 2
    ;;
esac

if [[ ! -s "${TASK_FILE}" ]]; then
  printf 'Error: task ticket not found or empty: %s\n' "${TASK_FILE}" >&2
  exit 2
fi

if ! command -v codex >/dev/null 2>&1; then
  printf 'Error: codex CLI not found in PATH\n' >&2
  exit 127
fi

BRANCH="codex/${SLUG}"
WORKTREE_DIR="${REPO_ROOT}/.work/worktrees/${SLUG}"

if [[ -e "${WORKTREE_DIR}" ]]; then
  printf 'Error: worktree path already exists: %s\n' "${WORKTREE_DIR}" >&2
  exit 1
fi

if git -C "${REPO_ROOT}" show-ref --verify --quiet "refs/heads/${BRANCH}"; then
  printf 'Error: branch already exists: %s\n' "${BRANCH}" >&2
  exit 1
fi

BASE_SHA="$(git -C "${REPO_ROOT}" rev-parse "${BASE_REF}")"
mkdir -p "${REPO_ROOT}/.work/worktrees"
git -C "${REPO_ROOT}" worktree add --quiet -b "${BRANCH}" "${WORKTREE_DIR}" "${BASE_SHA}"

mkdir -p "${WORKTREE_DIR}/.tmp"
cp "${TASK_FILE}" "${WORKTREE_DIR}/.tmp/task.md"

RUN_LOG="${WORKTREE_DIR}/.tmp/run.log"
REPORT_FILE="${WORKTREE_DIR}/.tmp/report.md"
LAST_MSG_FILE="${WORKTREE_DIR}/.tmp/last-message.md"

PROMPT="$(cat <<'EOF'
Follow AGENTS.md strictly and complete the ticket in `.tmp/task.md`.
- Save long test/build stdout and stderr to `.tmp/run.log`.
- Write `.tmp/report.md` with at most 5 lines covering: changed files, verification results, remaining risks, and the `.tmp/run.log` path.
- Apply the stop rule and 3-strike loop breaker; do not touch live credentials or unrelated test files.
EOF
)"
PROMPT+=$'\n\n'"$(cat "${WORKTREE_DIR}/.tmp/task.md")"

CODEX_ARGS=(
  exec
  -C "${WORKTREE_DIR}"
  -m "${MODEL}"
  -s workspace-write
  --disable fast_mode
  -o "${LAST_MSG_FILE}"
)

if [[ "${MODE}" == "persistent" ]]; then
  # Separate persistent mode: never combine with --effort / reasoning.effort
  if [[ -n "${CODEX_PERSISTENT_PROFILE:-}" ]]; then
    CODEX_ARGS+=(-p "${CODEX_PERSISTENT_PROFILE}")
  fi
else
  CODEX_ARGS+=(--effort "${MODE}")
fi

set +e
codex "${CODEX_ARGS[@]}" "${PROMPT}" >"${RUN_LOG}" 2>&1
EXEC_RC=$?
set -e

if [[ ! -s "${REPORT_FILE}" && -s "${LAST_MSG_FILE}" ]]; then
  cp "${LAST_MSG_FILE}" "${REPORT_FILE}"
fi
rm -f "${LAST_MSG_FILE}"

git -C "${WORKTREE_DIR}" diff --stat "${BASE_SHA}"
printf '%s\n' "${REPORT_FILE}"

exit "${EXEC_RC}"
