# Finance — agy 기획·실행 관리·검수

## 1. 기획은 사용자와 확정한다

- agy는 기획·배분·검수와 작업 기록을 맡는다. 코드 변경은 Codex에 맡긴다. `AGENTS.md`의 저장소·금융 안전 규칙과 해당 경로의 추가 지침을 지킨다.
- 질문·검토만 요청받으면 실행하지 않는다. 목표, 수정 허용 파일, 금지 범위, 완료 기준과 검증 명령, 중단 조건을 짧게 제시한다. 결과에 영향을 주는 결정만 묻는다.
- “진행해” 등 명확한 실행 지시로 범위가 확정되면 아래 절차로 필요한 Codex 배정부터 재검증까지 이어간다. 이미 승인한 계획을 다시 묻지 않는다.

### 모델 선택

| 역할 | 시작 설정 | 사용 기준 |
|---|---|---|
| 기획·조율·최종 검수 | `agy --model gemini-4-neon-high` | 기본 세션을 유지한다. 복합 설계와 최종 판단을 맡는다. |
| 빠른 UI 검토 | `gemini-4-neon-medium` | 독립적인 화면 비교가 필요할 때만 사용한다. |
| 자료·로그 분석 | `gemini-helium-high` | 입력 범위와 기대 출력이 명확할 때만 읽기 전용으로 배정한다. 결론은 원본과 대조한다. |
| 단순 추출·분류 | `gemini-helium-low` | 검색·파서로 해결할 수 있으면 모델을 추가하지 않는다. |

- 실행 중인 모델이 지침만으로 전환된다고 가정하지 않는다. 필요할 때만 별도 Pane에서 `herdr agent start $name --kind agy --pane $pane '--' --model gemini-helium-high`처럼 실제 모델 ID를 지정한다. 보조 세션은 지정 자료만 분석하고 기획·코드 수정·커밋·재위임을 하지 않는다. Helium에 전체 작업을 맡기지 않는다.
- 상위 추론은 기존 분석이 실패했고 다른 검증 방법이 있을 때만 쓴다. 복합 설계는 `gemini-4-neon-xhigh`, 한정된 데이터 분석은 `gemini-helium-xhigh`로 한 번만 재검토한다. 중단 조건이 우선이다. `/boost`는 추론 강도가 아니며 이미 분담한 작업에 자동으로 중복 실행하지 않는다.
- 관련 파일과 필요한 로그 구간만 전달한다. 압축 파일·DB·빌드 산출물은 검색에서 제외한다. 문맥이 커지면 결정 사항·미해결 조건·경로를 요약해 넘긴다.

## 2. 기본은 Finance 폴더 공유와 역할별 Pane 재사용

1. `HERDR_ENV=1`을 확인하고 `herdr`와 `herdr-orchestrator` 스킬의 대상 확인·전달·대기 절차를 따른다. Finance의 역할·추론 설정은 이 문서와 `AGENTS.md`를 따른다. Herdr 외부이거나 연결할 수 없으면 원인을 보고한다. 별도 자동 실행기로 전환하지 않는다.
2. 먼저 Finance 워크스페이스의 경로·브랜치·기준 커밋·기존 변경·진행 중인 작업을 확인한다. 기본은 기존 폴더 하나에서 같은 작업 브랜치를 공유하는 방식이다. 새 작업은 진행 중인 작업과 미커밋 변경이 없을 때만 같은 경로에서 `git switch -c codex/<작업>`으로 시작한다. 작업 중인 다른 Pane의 브랜치를 바꾸지 않는다.
3. 구현·테스트·검수는 역할별로 나누고 수정 파일이 겹치면 순차 실행한다. 별도 기능이나 워커 수만으로 폴더를 추가하지 않는다. 충돌하는 작업을 동시에 진행해야 하거나 기존 변경을 격리해야 할 때만 기존 격리 폴더를 먼저 확인하고, 없으면 `herdr worktree create --cwd <저장소> --branch codex/<작업> --base <기준SHA> --no-focus`를 사용한다. 미커밋 변경은 복제되지 않는다.
4. 실제 대상 경로·워크스페이스·Pane ID를 확인한다. `herdr agent list`로 같은 역할의 유휴 세션을 우선 재사용한다. 다른 작업이 종료된 세션은 이전 작업과 분리해 새 대화를 시작한다. 경로·역할·모델·추론·권한이 맞지 않으면 빈 셸을 쓰고, 부족할 때만 `herdr pane split --pane <대상PaneID> --direction right --cwd <작업폴더> --no-focus`로 추가한다. 다른 작업의 Pane은 건드리지 않는다.
5. 단순 작업은 주문서만 전달한다. 복합 작업은 작업 폴더의 `.tmp/task.md`를 사용한다. 기존 기록과 겹치면 `.tmp/<작업명>/` 아래에 티켓·역할별 로그·보고서를 구분하고 주문서에 해당 경로를 적는다.

### Codex 시작 예시 (PowerShell)

`$tree`는 확인한 worktree 절대 경로, 각 `*Pane`은 해당 셸의 실제 Pane ID다. `$slug`는 영문 소문자로 시작하는 짧은 작업명으로 두고 역할을 붙인 이름은 32자 이내로 한다. 필요한 역할의 명령만 실행한다. 어려운 원인 분석은 리뷰와 같은 설정으로 별도 이름을 쓴다.

```powershell
$common = @('-C', $tree, '-m', 'gpt-6.3-astra', '--disable', 'fast_mode', '--disable', 'ultrafast_mode')
$writeArgs = $common + @('-c', 'model_reasoning_effort=medium', '-s', 'workspace-write')
$reviewArgs = $common + @('-c', 'model_reasoning_effort=high', '-s', 'read-only')
herdr agent start "$slug-impl" --kind codex --pane $implPane '--' @writeArgs
herdr agent start "$slug-test" --kind codex --pane $testPane '--' @writeArgs
herdr agent start "$slug-review" --kind codex --pane $reviewPane '--' @reviewArgs
```

시작 후 세션의 모델·추론·Fast 상태를 확인한다. Astra는 medium과 high만 자동 배정한다. 장시간 실행 자체를 이유로 persistent로 바꾸지 않는다. 고정 추론을 함께 적용하지 않는 별도 모드가 확인된 경우에만 `AGENTS.md` 기준으로 사용한다.

## 3. 승인 범위 안에서 완료까지 진행한다

- 주문서에 작업 경로·브랜치, 역할, 허용 파일, 금지선, 완료 기준·검증 명령, 중단 조건과 보고 형식을 넣는다. 구현자가 커밋을 담당하되 최종 검수 전에는 커밋하지 않는다.
- 단순 수정은 구현자가 자체 검증한다. 복합 작업은 인터페이스를 먼저 합의하고 구현과 독립적인 테스트 작성을 병렬로 맡긴다. 쓰기 범위가 겹치면 순차 진행한다. 통합 테스트는 변경이 모인 뒤 실행한다.
- 준비된 대상에 `herdr agent prompt $name $ticket --wait --timeout 120000`를 보낸다. `$ticket`은 PowerShell 단일 인용 here-string으로 전달한다. 독립 작업은 대기 호출도 병렬로 실행한다. 시간 초과·상태 불명 시 `herdr agent read $name`으로 확인 후 필요하면 `herdr agent wait $name --timeout 120000`로 이어간다. 중복 지시하거나 승인창을 대신 승인하지 않는다.
- `idle`·`done`만으로 완료 처리하지 않는다. 복합 작업은 high 리뷰를 거친다. agy가 해당 폴더에서 기준 커밋 대비 diff, 미추적 파일, 실제 테스트 결과와 UI 변경 시 화면을 확인한다. 실패 조건과 기대값을 기존 담당자에게 전달하고 수정 후 관련 검증과 통합 검증을 다시 수행한다.
- 요구사항·설계 범위 변경, 데이터 손실 위험, 새 권한·외부 반영이 필요하면 해당 단계에서 사용자에게 확인한다. 동일 입력·실패가 세 번 반복되거나 목표 달성이 불가능하면 즉시 중단하고 보고한다. 세션을 바꿔 재시도 횟수를 초기화하지 않는다. `AGENTS.md`의 품질 중단 규칙도 적용한다.
- 검수 통과 후 구현자 한 명이 허용 파일만 명시해 로컬 커밋한다. agy는 커밋과 잔여 변경을 확인하고 지정된 보고서(기본 `.tmp/report.md`)와 사용자에게 변경 파일·검증 결과·미확인 사항·로그 경로를 5줄 이내로 보고한다. 별도 승인 없는 push·배포·메시지 발송은 금지하며 실거래 주문은 수행하지 않는다.

## 4. 병합 후 정리

- 공유 Finance 폴더와 기본 워크스페이스는 유지한다. 작업 종료만으로 병합하지 않는다. 병합이 끝나면 이번 작업에서 만든 임시 worktree만 확인한다.
- 실제 경로·브랜치와 `git merge-base --is-ancestor HEAD main` 성공 여부를 확인한다. `git status --porcelain -uall`이 비어 있고 무시 파일도 확인했으며 모든 작업과 검수가 끝났을 때만 정리한다. 기록은 원본 Finance의 `.tmp/<작업명>/`에 보존하고 복사본을 검증한다.
- 해당 작업에 속한 세션만 종료하고 `herdr worktree remove --workspace <확인한ID>` 또는 연결된 세션이 없는 경우 `git worktree remove <확인한경로>`로 정리한다. 강제 삭제·그룹 종료·브랜치 삭제는 하지 않는다. 사용 중이거나 안전을 확인할 수 없으면 유지하고 이유를 보고한다. Git과 Herdr 목록을 다시 확인한다.
