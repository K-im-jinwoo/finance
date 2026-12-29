# Finance repository guide

- Finance is the canonical repository for the stock engine, stock Hermes profiles, dashboard and local paper ledger.
- Dashboard: `src/research_dashboard`, `web`, `scripts`, `tests`.
- Engine: `engine/src/stock_assistant`; follow `engine/AGENTS.md` for engine changes.
- `vendor/stock-assistant` and `docs/reference` are archived validation evidence. Do not update them as active source.
- Full verification: `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/verify.ps1 -Python <Python 3.12+ executable>`.
- Use `codex/<task>` branches. Commit explicit files; inspect changes and verification before merging into `main`.
- The initial engine import preserves original commit IDs. Do not squash its integration merge or rewrite existing history.
- Preserve original stock worktrees and their changes. Do not reset, clean, remove or archive them without explicit approval.
- Keep credentials, account data, databases, runtime state, local backup bundles and logs outside Git.
- Tests are offline and use fixtures or mocks. Do not send Telegram messages or write production data from tests.
- Preserve the approved paper-account policy. Never create, modify or cancel real brokerage orders.
- GitHub changes do not deploy to the server. Production deployment requires separately confirmed approval.

## Codex CLI (GPT-6.3 Astra) execution rules

- **Model & mode**:
  - Default daily implementation/edits: `gpt-6.3-astra` with `medium` reasoning effort.
  - Final audits and difficult debugging: `high` reasoning effort.
  - Long unattended autonomous runs (only large tasks with explicit verification commands and stop conditions): `persistent` as a separate mode without specifying `reasoning.effort` alongside it, with Fast disabled.
  - Disallowed: Astra `xhigh`, `max`, and `Fast` mode (`service_tier = "fast"` must stay disabled).
  - OAuth quality guard: If reasoning effort drops sharply on the ChatGPT OAuth subscription path or low-quality output arrives after a capacity error, stop immediately and report.
- **Stop rule**: Once you judge the target unreachable under the constraints, that judgment ends the search. Do not start new variants, micro-tuning, or extra ablations after it, and do not keep polishing when recent changes only move results within measurement noise. Finish only what is needed to leave your best state correct and verified, keep that verified progress (commit it when working in a Git worktree), and report immediately with the reusable mechanisms, findings, and what failed.
- **Loop breaker**: If the same input or failure occurs 3 times in a row, stop immediately before a 4th retry and report.
- **Output folding**: Save long test or build stdout/stderr to `.tmp/run.log`. In conversation and `.tmp/report.md`, write only a summary within 5 lines (changed files, verification result, remaining risks) plus the log path.
- **Financial & repo guardrails**: Mask API keys, tokens, and live-trading settings and never modify them without approval. Do not arbitrarily modify test files. Isolate work in a `git worktree` whenever possible.
