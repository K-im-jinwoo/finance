# 장전·장중·장마감 시황 브리핑

저장소 루트에서 Python 3.12 이상으로 실행한다.

```sh
python3 -B scripts/run_market_briefing.py --root . --phase pre-market --ai-mode off --dry-run
python3 -B scripts/run_market_briefing.py --root . --phase intraday --as-of 2025-01-03T12:00:00+09:00 --ai-mode off --dry-run
```

`--dry-run`을 빼면 기존 연구 DB의 `research_inputs`에 `market_briefing/ALL`을 저장한다.
두 DB 모두 미리 준비해야 한다. 기본 경로는 `.runtime/stock-assistant.sqlite3`과
`.runtime/unified-research-inputs.sqlite3`이며 `STOCK_DATABASE_PATH`와
`STOCK_UNIFIED_RESEARCH_DATABASE`가 우선한다. 시세 스냅샷에는
`DAYTRADE_STATE_ROOT`(기본 `.runtime/daytrade`)의 당일 모의 원장도 조회한다.
대시보드는 저장된 결과만 읽는다.

최근 두 거래일의 공통 종목으로 등락을 계산한다. 거래대금은 종가와 거래량을 곱해 합산한 추정치다.
상승·하락·추정 거래대금별 상위 5개와 최근 48시간의 뉴스 최대 20건, 최근 3일의 DART 공시
최대 10건, 통합·스윙 후보 및 시장 폭을 사용한다. 기준 시각 이후에 관측·발표한 자료는 제외한다.
자료가 늦게 수집되면 일봉 날짜와 보고서 저장 시각이 브리핑 날짜보다 앞설 수 있다.

## 데이터 범위

기본값은 `--live-feeds off --news-mode off`다. `--as-of`를 지정하거나 `--dry-run`을
사용하면 저장된 자료만 읽고 시세·뉴스 요청과 사용량 예약을 하지 않는다. AI도 사용하지 않는
오프라인 실행은 `--ai-mode off`를 함께 지정한다. 대시보드 GET은 생성기를 실행하지 않는다.

- `--live-feeds auto`는 장전 미국장(Yahoo 일간 차트), 국내 지수(네이버)와 수급(KRX 조회)을
  요청당 5초로 제한한다. 외부 결과가 없으면 유효한 기존 `briefing_us_market/US`,
  `briefing_kr_flow/KR`를 조회한다. 유효기간은 미국장 5일, 국내 7일이며 장중·마감은 당일만 사용한다.
  응답 형식이나 접근 정책이 바뀌면 해당 자료를 생략한다. 순매수 금액 단위는 원이다.
- `--news-mode auto`는 서비스에 설정된 네이버 키 파일과 기존 공유 비용 장부가 있을 때만
  `BRIEFING` 범위에서 1회 최대 8건의 요청을 예약한다. 기본·스윙과 일·월 한도는 공유한다.
  검색 결과의 제목·요약은 관련 보도이며 등락 원인을 확정하지 않는다. 장부나 키 파일을 생성하지 않는다.
  DART 수집기가 접수일만 아는 공시에는 서울 시간 일말을 발행 시각으로 기록하므로
  같은 날 장중에는 해당 공시가 빠질 수 있다. 네이버 보도는 뉴스로만 표시한다.
- 주가 DB의 `market_quotes`·`intraday_candles`와 당일 비합성 daytrade 관측을 먼저 읽는다.
  실행 시각과 별개로 08:30, 12:00, 18:00 KST까지 최근 5분 이내의 시세만 쓴다.
  장전·장중은 직전 일봉, 시간외는 당일 일봉 종가 대비다. 이후 관측된 가격을 소급하지 않는다.
  통합 시세로 특정 거래소의 체결을 단정하지 않는다. 수집 범위가 좁으면 관측 수를 함께 확인한다.
- 선택적인 Toss 보충 조회는 `DAYTRADE_TOKEN_CACHE`(또는 `STOCK_TOSS_AUTH_CACHE_DIR`)와
  `DAYTRADE_CLIENT_ID_FILE`의 기존 유효한 캐시만 읽는다. 토큰 발급·갱신·무효화는 하지 않는다.
  시세는 200종목 단위 최대 20회, 보충 1분봉은 최대 12종목으로 제한한다. 시세가 없으면
  해당 스냅샷을 생략하고 날짜가 표시된 일봉을 유지한다. 장전 실제 관측이 있어야 08:30 비교를 표시한다.
- 등락 분포는 비교 가능한 종목의 반올림 전 등락률을 집계한다. 상한가는 +29.5% 이상으로
  추린 후보이며, 장중 관측이 있으면 해당 표본으로 분포와 테마 평균을 다시 계산한다.
- 종목별 대표 테마는 저장된 `dart_profile`과 `securities`, 회사명 사전, 선택적 KRX 업종 조회를
  조합해 하나씩 배정한다. 미분류 종목은 테마 평균에서 제외하고 분류 수와 전체 비교 수를 표시한다.
  트리맵은 종목 수에 평균 등락 폭(최대 10%)을 반영해 면적을 정하고 작은 칸은 가독성을 위해 키운다.
  관련주는 같은 시점과 같은 테마에서 방향이 일치하는 종목만 최대 4개까지 덧붙인다.
- 개장·휴장은 저장된 `market_calendar/KR`의 당일과 익일 자료를 사용한다. 청약·신규상장은
  별도로 저장된 `briefing_schedule`의 단일 일정이나 `events` 배열에서 오늘부터 7일 후까지 읽는다.
  각 항목에는 `kind`(`IPO`, `LISTING`, `NEW_LISTING`), `date`(YYYY-MM-DD), `label` 또는
  `name`을 넣고 필요하면 `time`(서울 HH:MM)을 지정한다. 정정·취소는 같은 `event_id`로 기록한다.
  `CANCELLED`, `CANCELED`, `WITHDRAWN`, `POSTPONED` 상태는 노출하지 않는다.
  해당 입력이 없으면 청약·신규상장 일정은 생략한다.

기본값 `--ai-mode auto`는 `HERMES_BRIEFING_BIN` 또는 기본 경로
`/home/ubuntu/.local/bin/hermes`에 파일이 있으면 stock-market 프로필을 호출한다.
`hermes`는 파일 확인 없이 호출을 시도한다. 85초 초과, 실행 실패, 16,000바이트 초과 또는
응답 형식 오류 시 저장 근거로 작성한다(`FALLBACK_EVIDENCE`). `off`는 항상 로컬로 작성한다.

## systemd 템플릿

별도 배포 승인 후 서비스 템플릿과 타이머 세 개를 함께 설치한다.
서비스의 작업 경로와 DB 경로, ubuntu 사용자의 연구 DB 및 SQLite 저널 생성 권한을 먼저 확인한다.
AI 호출을 위해 서비스의 네트워크 격리를 해제하고 stock-market 프로필 디렉터리 쓰기를 허용한다.
배포 전에 모델 제공자에게 전달될 뉴스·공시·시세·보고서 후보의 범위와 프로필 인증을 확인한다.
템플릿은 `--live-feeds auto --news-mode auto`를 지정한다. 공유 뉴스 장부 경로가 기존 수집기와
같은 파일인지, Toss 캐시와 키 파일을 읽을 수 있는지 별도 배포 검수 때 확인한다.
기존 뉴스 수집기는 모르는 쿨다운 범위가 있으면 예약을 중단한다. 따라서 장부를 공유하는 모든
프로세스에 `BRIEFING`을 인식하는 버전이 반영된 뒤 브리핑 뉴스 수집을 켠다.
격리 운영 시 서비스에 `PrivateNetwork=true`와 `--ai-mode off --live-feeds off --news-mode off`를 적용한다.
원본 주가 DB는 읽기 전용이다. 타이머는 서울 시간 월~금 장전 08:35, 장중 12:00,
장마감 18:10에 실행하며 휴장일도 포함한다. Persistent=true로 놓친 실행은 재가동 시점의
자료를 사용한다. 과거 시점 재현 시에는 시간대가 포함된 `--as-of`를 지정한다.
