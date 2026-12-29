# 저장 자료 기반 시황 브리핑

저장소 루트에서 Python 3.12 이상으로 실행한다.

```sh
python3 -B scripts/run_market_briefing.py --root . --phase pre-market --dry-run
python3 -B scripts/run_market_briefing.py --root . --phase intraday --as-of 2025-01-03T12:00:00+09:00 --dry-run
```

`--dry-run`을 빼면 기존 연구 DB의 `research_inputs`에 `market_briefing/ALL`을 저장한다.
두 DB 모두 미리 준비해야 한다. 기본 경로는 `.runtime/stock-assistant.sqlite3`과
`.runtime/unified-research-inputs.sqlite3`이며 `STOCK_DATABASE_PATH`와
`STOCK_UNIFIED_RESEARCH_DATABASE`가 우선한다. 장중과 장마감에는
`DAYTRADE_STATE_ROOT`(기본 `.runtime/daytrade`)의 당일 모의 원장도 조회한다.
대시보드는 저장된 결과만 읽는다.

최근 두 거래일의 공통 종목으로 등락을 계산한다. 거래대금은 종가와 거래량을 곱해 합산한 추정치다.
뉴스는 최근 7일간 검색 기록이 있는 종목 수이며 공시는 같은 기간에 관측·발표된 고유 URL 수다.
자료가 늦게 수집되면 일봉 날짜와 보고서 저장 시각이 브리핑 날짜보다 앞설 수 있다.

## systemd 템플릿

별도 배포 승인 후 서비스 템플릿과 타이머 세 개를 함께 설치한다.
서비스의 작업 경로와 DB 경로, ubuntu 사용자의 연구 DB 및 SQLite 저널 생성 권한을 먼저 확인한다.
원본 주가 DB는 읽기 전용이다. 타이머는 서울 시간 월~금 장전 08:40, 장중 12:00,
장마감 15:40에 실행하며 휴장일도 포함한다. Persistent=true로 놓친 실행은 재가동 시점의
자료를 사용한다. 과거 시점 재현 시에는 시간대가 포함된 `--as-of`를 지정한다.
