"""13일차 사용량 → 월/연 견적 계산 (서버리스안, 서울 리전, USD, 프리 티어 제외 기준).

단가 출처: AWS Price List API (offers/v1.0/aws/<서비스>/current/ap-northeast-2/index.json), 조회 2026-12-07.
가정값은 2일차_④비용_운영계획.md 1장과 같습니다. 이 스크립트의 숫자가 원본이며 문서는 이 출력을 옮겨 적었습니다.
실행: python cost_calc.py
"""

# ── 1. 사용량 가정 (피크 월 = 홈경기 4경기) ──────────────────────────────
GAMES = 4                    # 피크 월 홈경기 수 (2023~2026 실제 최대 4경기/월, 1일차 슬라이드 가정과 같음)
NON_GAME_DAYS = 26
USERS_PER_GAME = 3_100       # 평균 관중 10,342명 × 이용률 30% [가정]
SESSION_MIN = 10             # 1인 화면 열람 시간 [가정]
REFRESH_SEC = 5              # 자동 갱신 주기 (KPI 5초와 맞춤) [가정]
EVENTS_PER_GAME = 2_430      # 가상 입출차 로그 75경기 평균 입차 1,214 + 출차 1,214
EVENTS_PER_NON_GAME_DAY = 1_000   # 평시 점유 527대의 하루 회전 [가정]
COLLECT_PER_MONTH = 60 * 24 * 30  # EventBridge 1분 주기 외부 주차 API 수집 (1일차 설계)

req = {
    "GET /parking": USERS_PER_GAME * (SESSION_MIN * 60 // REFRESH_SEC) * GAMES + 50 * 5 * NON_GAME_DAYS,
    "POST /parking/events": EVENTS_PER_GAME * GAMES + EVENTS_PER_NON_GAME_DAY * NON_GAME_DAYS,
    "GET /prediction": USERS_PER_GAME * GAMES + 100,
    "GET /transport": USERS_PER_GAME * GAMES,
    "POST·DELETE /subscriptions": 1_000 + 100,
    "/admin/*": 10 * 200 * GAMES,
}
api_total = sum(req.values())

lambda_short = api_total + req["POST /parking/events"] + GAMES   # API + Streams 처리 + 알림 발송
lambda_collect = COLLECT_PER_MONTH
lambda_invocations = lambda_short + lambda_collect
gb_s = lambda_short * 0.100 * 0.125 + lambda_collect * 1.0 * 0.125   # 128MB, 100ms / 수집 1초

wru = req["POST /parking/events"] * 2 + COLLECT_PER_MONTH * 1 + 100 + req["POST·DELETE /subscriptions"]
rru = (req["GET /parking"] * 4 + req["GET /prediction"] * 1 + req["GET /transport"] * 5
       + req["/admin/*"] * 10)   # 강력한 일관성 읽기, 항목 4KB 이하
log_gb = lambda_invocations * 0.5 / 1024 / 1024   # 호출당 로그 약 0.5KB [가정]

# ── 2. 단가 (USD, 서울) ────────────────────────────────────────────────
P = {
    "apigw_rest_per_req": 3.50 / 1e6,
    "lambda_req": 0.20 / 1e6,
    "lambda_gb_s": 0.0000166667,
    "ddb_wru": 0.68 / 1e6,
    "ddb_rru": 0.1355 / 1e6,
    "cw_ingest_gb": 0.76,
    "cw_store_gb": 0.0314,
    "cw_insights_gb": 0.0076,
    "cw_alarm": 0.10,
    "cw_dashboard": 3.00,       # 공식 요금 페이지 값 [확인 필요: 가격표 파일에서 찾지 못함, 계산기로 확인]
    "cw_gmd_metric": 0.01 / 1000,
    "sns_email": 2.00 / 100_000,
    "sqs_req": 0.40 / 1e6,
    "cognito_lite_mau": 0.0055,
    "s3_gb": 0.025,
    "s3_put": 0.0045 / 1000,
}

items = [
    ("API Gateway (REST)", f"{api_total:,} 요청", api_total * P["apigw_rest_per_req"]),
    ("Lambda 요청", f"{lambda_invocations:,} 호출", lambda_invocations * P["lambda_req"]),
    ("Lambda 실행", f"{gb_s:,.1f} GB-초", gb_s * P["lambda_gb_s"]),
    ("DynamoDB 쓰기 (온디맨드)", f"{wru:,} WRU", wru * P["ddb_wru"]),
    ("DynamoDB 읽기 (온디맨드, 강력한 일관성)", f"{rru:,} RRU", rru * P["ddb_rru"]),
    ("DynamoDB 저장", "1GB 미만 (첫 25GB 0원)", 0.0),
    ("EventBridge Scheduler", f"{COLLECT_PER_MONTH:,} 호출 (첫 1,400만 0원)", 0.0),
    ("CloudWatch 로그 수집", f"{log_gb:.2f} GB", log_gb * P["cw_ingest_gb"]),
    ("CloudWatch 로그 보관 (30일)", f"{log_gb:.2f} GB-월", log_gb * P["cw_store_gb"]),
    ("CloudWatch Logs Insights", "1 GB 스캔", 1 * P["cw_insights_gb"]),
    ("CloudWatch 경보", "표준 4개", 4 * P["cw_alarm"]),
    ("CloudWatch 대시보드", "1개", 1 * P["cw_dashboard"]),
    ("CloudWatch GetMetricData", "10,000 지표", 10_000 * P["cw_gmd_metric"]),
    ("SNS 이메일 알림", f"{1_000 * GAMES:,} 건", 1_000 * GAMES * P["sns_email"]),
    ("SQS (DLQ)", "100 요청", 100 * P["sqs_req"]),
    ("Cognito (Lite, 관리자)", "10 MAU", 10 * P["cognito_lite_mau"]),
    ("S3 (정적 웹·과거 CSV)", "0.06 GB · PUT 100", 0.06 * P["s3_gb"] + 100 * P["s3_put"]),
]

if __name__ == "__main__":
    print("월 요청 수")
    for k, v in req.items():
        print(f"  {k:<28}{v:>12,}  ({v / api_total:.1%})")
    print(f"  {'합계':<28}{api_total:>12,}\n")
    print(f"Lambda 호출 {lambda_invocations:,} · {gb_s:,.1f} GB-초 · WRU {wru:,} · RRU {rru:,} · 로그 {log_gb:.3f} GB\n")
    total = 0
    for name, usage, cost in items:
        total += cost
        print(f"  {name:<34}{usage:<30}{cost:>9.4f} USD")
    print(f"\n월 합계          {total:.2f} USD")
    print(f"연 기본 비용     {total * 12:.2f} USD  (월 × 12)")
    print(f"예비비 20%       {total * 12 * 0.2:.2f} USD")
    print(f"연간 예산        {total * 12 * 1.2:.2f} USD  (월 × 12 × 1.2)")
    print("\n비교용: 같은 요청을 HTTP API($1.23/백만)로 받으면 API Gateway "
          f"{api_total * 1.23 / 1e6:.2f} USD/월 (14일차 비교용 메모)")
