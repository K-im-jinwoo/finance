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

## Herdr 작업 분담

- agy가 기획과 최종 검수를 맡고, 아래 Codex 실행 규칙은 Codex에만 적용한다. 직접 요청받은 단일 Codex 작업은 기존 절차대로 처리한다.
- 위임받은 Codex는 작업 시작 전 현재 경로·브랜치와 주문서의 허용 파일을 대조한다. 다른 워커에게 재위임하거나 별도 worktree를 생성하지 않는다. 승인된 범위 안에서 구현·검증·재작업을 이어간다.
- 기본은 기존 Finance 폴더와 작업 브랜치를 공유하고 역할별 Pane을 재사용하는 방식이다. 구현자(medium)는 기능 코드, 테스터(medium)는 지정된 테스트만 수정한다. 실패를 감추는 검증 약화·삭제·스킵은 금지한다. 같은 파일이나 빌드 산출물을 쓰는 작업은 순서대로 실행한다.
- 공유 폴더에서는 담당자 한 명만 Git 상태를 변경한다. 다른 작업이 진행 중이면 브랜치를 전환하지 않는다. 기능이나 역할이 추가됐다는 이유만으로 worktree를 만들지 않는다. 충돌을 피하기 위해 독립된 체크아웃이 꼭 필요할 때만 조율자가 분리한다.
- 임시 worktree는 조율자가 병합 후 정리한다. 이번 작업에서 생성한 폴더만 대상으로 하며, main 포함 여부·미커밋 및 미추적 파일·무시 파일·실행 중인 세션을 확인한다. 보존할 기록은 먼저 원본 폴더에 복사·검증한다. 진행 중인 작업이나 미확인 파일이 있으면 남겨 두고 보고한다. 강제 삭제하지 않는다.
- 리뷰어(high)는 읽기 전용으로 요구사항 누락·회귀·검증 공백을 확인하고 파일 위치와 재현 조건을 보고한다. 어려운 원인 분석은 디버거(high)가 맡는다. 수정은 해당 파일 담당자에게 돌려보낸다.
- 위임 작업에서 스테이징·커밋은 agy가 지정한 한 명만 검수 후 수행한다. 다른 워커는 중단 시에도 작업을 보존하고 보고만 한다. 범위 변경·데이터 손실 위험·추가 권한이 필요하면 해당 작업을 멈추고 agy에 알린다.

## Codex CLI (GPT-6.3 Astra) execution rules

- **Model & mode**:
  - Finance defaults in `.codex/config.toml`: `gpt-6.3-astra` with `medium` reasoning effort for implementation and test design. Run deterministic checks directly.
  - Use `high` for final audits, difficult debugging and complex cross-module reasoning. Keep routine edits on medium. Pass relevant excerpts and paths instead of entire histories or large logs.
  - Long unattended autonomous runs (only large tasks with explicit verification commands and stop conditions): `persistent` as a separate mode without specifying `reasoning.effort` alongside it, with Fast disabled.
  - Disallowed: Astra `xhigh`, `max`, and `Fast` mode (`service_tier = "fast"` must stay disabled).
  - OAuth quality guard: Stop and report an observable sharp effort drop or a capacity error followed by a failed quality check (e.g. missing required validation or claims contradicted by the diff). A short answer alone is insufficient evidence. Never silently switch credentials, provider or billing path.
- **Stop rule**: Once you judge the target unreachable under the constraints, that judgment ends the search. Do not start new variants, micro-tuning, or extra ablations after it, and do not keep polishing when recent changes only move results within measurement noise. Finish only what is needed to leave your best state correct and verified, keep that verified progress (commit in a solo Git worktree, follow the designated committer rule in a shared one), and report immediately with the reusable mechanisms, findings, and what failed.
- **Loop breaker**: If the same input or failure occurs 3 times in a row, stop immediately before a 4th retry and report.
- **Output folding**: Save long test or build stdout/stderr to `.tmp/run.log`. Use the assigned task subdirectory under `.tmp/` for all outputs when specified. Concurrent writers use separate `.tmp/<role>.log` files. Read-only workers report in their pane. Keep completion summaries within 5 lines (changed files, verification results, remaining risks and log paths). Only the coordinator writes the combined `.tmp/report.md` in a delegated worktree. For solo work, Codex writes it directly.
- **Financial & repo guardrails**: Mask API keys, tokens, and live-trading settings and never modify them without approval. Do not arbitrarily modify test files.
