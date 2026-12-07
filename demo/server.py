"""대전하나시티즌 스마트 경기장 주차 — 로컬 데모 서버 (13일차 · 미니프로젝트 2일차)

IDD 중 [구현] 3개만 동작합니다 (2일차_①제작기준표.md 3장).
  GET  /parking?stadium_id=DJWC                  실시간 주차 현황 (화면 B)
  POST /parking/events                           입·출차 이벤트 반영 (화면 A)
  GET  /prediction?match_id=..&ticket_count=..   혼잡 예측 (화면 C, 예매 수 없으면 최근 예측 조회)

데모 전용 (IDD 아님, 시연 준비용):
  POST /demo/reset   {"preset": "default" | "p4_full" | "p3_empty"}
  POST /demo/fail    {"on": true | false}   조회 API 장애(503) 시뮬레이션 → E6

설계와 다른 점:
  - API Gateway·Lambda·DynamoDB 대신 파이썬 표준 라이브러리 서버와 메모리 저장을 씁니다. 서버를 끄면 상태가 사라집니다.
  - DynamoDB 조건부 쓰기(attribute_not_exists, occupied < capacity)는 프로세스 잠금(Lock)으로 흉내 냅니다.
  - 인증(장치 API 키, 운영팀 로그인)은 생략했습니다.

화면은 ../docs 의 파일을 그대로 제공합니다 (visitor.html 한 페이지: 주차 현황 · 혼잡도 예측 · 운영 탭).
/config.js 만 서버가 만들어 realApi=true 를 알려 주므로, 화면의 브라우저용 가짜 API(mock-api.js)는 꺼집니다.

실행:
  python server.py          → 이 PC에서만: http://localhost:8770
  python server.py --lan    → 같은 Wi-Fi의 휴대폰에서도 접속 (Windows 방화벽 허용 창이 뜨면 '개인 네트워크'만 허용)
"""
import json
import socket
import sys
import threading
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).parent
WEB = ROOT.parent / "docs"
PORT = 8770
LAN = "--lan" in sys.argv
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml"}


def lan_ip():
    """같은 Wi-Fi에서 접속할 이 PC의 주소. 외부로 패킷을 보내지 않고 라우팅 표만 조회합니다."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()
KST = timezone(timedelta(hours=9))
STADIUM_ID = "DJWC"  # 대전월드컵경기장 (가상 ID)

# ── 가정값 (2일차_①제작기준표.md 4장, 7_데이터사전_가정값.csv) ─────────────────
CAPACITY = {"P1": 500, "P2": 450, "P3": 400, "P4": 407}   # 합계 1,757 [가정 · 역산값]
BASE_OCCUPIED = 527          # 평시 점유 차량 [가정]
CAR_FACTOR = 1 - 0.128 - 0.005 - 0.10   # 지하철 12.8%(중앙값) · 버스 0.5% · 기타 10% → 0.767
PERSONS_PER_CAR = 3

PRESETS = {
    # 1일차 슬라이드 관람객 화면 예시와 같은 값
    "default": {"P1": 470, "P2": 350, "P3": 240, "P4": 387},
    "p4_full": {"P1": 470, "P2": 350, "P3": 240, "P4": 407},   # E3용
    "p3_empty": {"P1": 470, "P2": 350, "P3": 0, "P4": 387},    # E4용
}

# 가상 예정 경기 (실제 일정 아님)
MATCHES = {
    "2027_001": {"label": "가상 경기 1 · 토 14:00 · 홈 개막전", "ref_attendance": 18590},
    "2027_002": {"label": "가상 경기 2 · 수 19:30 · 주중 경기", "ref_attendance": 6000},
    "2027_003": {"label": "가상 경기 3 · 일 16:30 · 주말 경기", "ref_attendance": 10342},
}

LOCK = threading.Lock()
STATE = {}
EVENTS = {}        # event_id -> 반영된 이벤트 내용 (중복 판정용)
FORECASTS = {}     # match_id -> 최근 예측 결과
FAIL = {"on": False}


def now_iso():
    return datetime.now(KST).isoformat(timespec="milliseconds")


def level_of(occupied, capacity):
    """점유율 등급: 여유 < 70% · 보통 70~90% 미만 · 혼잡 ≥ 90% (정수 비교로 경계값 오차 제거)"""
    if occupied * 10 >= capacity * 9:
        return "혼잡"
    if occupied * 10 >= capacity * 7:
        return "보통"
    return "여유"


def reset(preset="default"):
    with LOCK:
        STATE.clear()
        for lot_id, occ in PRESETS[preset].items():
            STATE[lot_id] = {"occupied": occ, "updated_at": now_iso()}
        EVENTS.clear()
        FAIL["on"] = False


def lot_view(lot_id):
    cap = CAPACITY[lot_id]
    occ = STATE[lot_id]["occupied"]
    return {
        "parking_id": lot_id,
        "capacity": cap,
        "occupied": occ,
        "available": cap - occ,
        "rate": round(occ / cap, 4),
        "level": level_of(occ, cap),
        "updated_at": STATE[lot_id]["updated_at"],
    }


def parking_snapshot():
    lots = [lot_view(k) for k in CAPACITY]
    cap = sum(CAPACITY.values())
    occ = sum(l["occupied"] for l in lots)
    return {
        "stadium_id": STADIUM_ID,
        "lots": lots,
        "total": {"capacity": cap, "occupied": occ, "available": cap - occ,
                  "rate": round(occ / cap, 4), "level": level_of(occ, cap)},
        "updated_at": max(l["updated_at"] for l in lots),
    }


def apply_event(body):
    """POST /parking/events. 반환: (status, payload)"""
    event_id = str(body.get("event_id") or "").strip()
    lot_id = str(body.get("parking_id") or "").strip()
    typ = str(body.get("type") or "").strip().upper()
    ts = str(body.get("ts") or "").strip() or now_iso()

    if not lot_id or not typ:
        return 400, {"code": "MISSING_FIELD", "message": "구역과 입/출차를 선택하세요."}
    if not event_id:
        return 400, {"code": "MISSING_FIELD", "message": "이벤트 ID가 없습니다."}
    if lot_id not in CAPACITY:
        return 400, {"code": "INVALID_PARKING_ID", "message": f"없는 주차장 ID입니다: {lot_id}"}
    if typ not in ("IN", "OUT"):
        return 400, {"code": "INVALID_TYPE", "message": "입출차 구분은 IN 또는 OUT이어야 합니다."}

    content = {"parking_id": lot_id, "type": typ}
    with LOCK:  # DynamoDB 조건부 쓰기 대신 잠금으로 '확인 → 반영'을 한 번에 처리
        if event_id in EVENTS:
            if EVENTS[event_id] == content:
                return 200, {"result": "DUPLICATE", "duplicate": True,
                             "message": "중복 이벤트 — 무시됨 (값 변경 없음)", **lot_view(lot_id)}
            return 409, {"code": "EVENT_ID_CONFLICT",
                         "message": "이미 다른 내용으로 처리된 이벤트 ID입니다. 새 이벤트 ID로 보내세요."}

        cap = CAPACITY[lot_id]
        occ = STATE[lot_id]["occupied"]
        if typ == "IN" and occ >= cap:
            return 409, {"code": "LOT_FULL", "message": "만차 구역 — 반영 불가", **lot_view(lot_id)}
        if typ == "OUT" and occ <= 0:
            return 409, {"code": "LOT_EMPTY", "message": "주차된 차량이 없는 구역 — 출차 반영 불가", **lot_view(lot_id)}

        before = level_of(occ, cap)
        STATE[lot_id]["occupied"] = occ + (1 if typ == "IN" else -1)
        STATE[lot_id]["updated_at"] = now_iso()
        EVENTS[event_id] = content  # 반영된 이벤트만 기록 (거절된 이벤트는 재시도 시 다시 판정)
        view = lot_view(lot_id)

    payload = {"result": "APPLIED", "duplicate": False, "event_id": event_id, "ts": ts,
               "message": f"{lot_id} {'입차' if typ == 'IN' else '출차'} 반영", **view}
    if view["level"] != before:
        payload["level_changed"] = {"from": before, "to": view["level"]}
        if view["level"] == "혼잡":
            payload["alert_preview"] = (f"[대전월드컵경기장] {lot_id} 주차장이 혼잡합니다 "
                                        f"(잔여 {view['available']}면). 여유 구역이나 대중교통을 이용해 주세요.")
    return 200, payload


def forecast(match_id, ticket_raw):
    """GET /prediction. ticket_raw=None 이면 최근 예측 조회."""
    if not match_id:
        return 400, {"code": "MISSING_FIELD", "message": "경기를 선택하세요."}
    if match_id not in MATCHES:
        return 404, {"code": "MATCH_NOT_FOUND", "message": f"없는 경기 ID입니다: {match_id}"}

    if ticket_raw is None:
        if match_id in FORECASTS:
            return 200, FORECASTS[match_id]
        return 404, {"code": "NO_FORECAST", "message": "아직 이 경기의 예측이 없습니다."}

    s = ticket_raw.strip().replace(",", "")
    if s == "":
        return 400, {"code": "INVALID_TICKET_COUNT", "message": "예매 수를 입력하세요."}
    if not s.lstrip("-").isdigit():
        return 400, {"code": "INVALID_TICKET_COUNT", "message": "예매 수는 숫자로 입력하세요."}
    tickets = int(s)
    if tickets < 0:
        return 400, {"code": "INVALID_TICKET_COUNT", "message": "예매 수는 0 이상이어야 합니다."}

    cap = sum(CAPACITY.values())
    cars = int(tickets * CAR_FACTOR / PERSONS_PER_CAR + 0.5)   # 반올림
    demand = cars + BASE_OCCUPIED
    level = level_of(demand, cap)
    if level == "혼잡":
        msg = ("주차 혼잡이 예상됩니다. 도시철도 1호선 월드컵경기장역 등 대중교통이나 "
               "주변 주차장 이용을 권장합니다.")
    elif level == "보통":
        msg = "주차장이 붐빌 수 있습니다. 경기 시작 1시간 전까지 도착을 권장합니다."
    else:
        msg = "주차 여유가 있을 것으로 예상됩니다."
    result = {
        "match_id": match_id,
        "match_label": MATCHES[match_id]["label"],
        "ticket_count": tickets,
        "expected_cars": cars,
        "expected_demand": demand,
        "capacity": cap,
        "expected_rate": round(demand / cap, 4),
        "shortage": max(0, demand - cap),
        "level": level,
        "message": msg,
        "alert_preview": (f"[대전하나시티즌] {MATCHES[match_id]['label']} 주차 혼잡 예상 "
                          f"(예상 {demand:,}대 / {cap:,}면). 대중교통 이용을 권장합니다.") if level == "혼잡" else None,
        "assumption": "예상 차량 = 예매 수 × 0.767 ÷ 3, 수요 = 차량 + 평시 527대 [가정]",
        "created_at": now_iso(),
    }
    FORECASTS[match_id] = result
    return 200, result


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n == 0:
            return {}
        return json.loads(self.rfile.read(n).decode("utf-8"))

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query, keep_blank_values=True)
        if u.path == "/config.js":
            ip = lan_ip() if LAN else None
            cfg = {"realApi": True, "lanUrl": f"http://{ip}:{PORT}/visitor.html" if ip else None}
            body = f"window.APP_CONFIG = {json.dumps(cfg)};".encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        name = "index.html" if u.path == "/" else u.path.lstrip("/")
        static = (WEB / name).resolve()
        if static.parent == WEB.resolve() and static.suffix in STATIC_TYPES and static.is_file():
            body = static.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", STATIC_TYPES[static.suffix])
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if u.path == "/parking":
            if FAIL["on"]:
                return self._send(503, {"code": "SERVICE_UNAVAILABLE", "message": "조회 API 장애 (시뮬레이션)"})
            sid = (q.get("stadium_id") or [""])[0]
            if not sid:
                return self._send(400, {"code": "MISSING_FIELD", "message": "경기장 ID가 필요합니다."})
            if sid != STADIUM_ID:
                return self._send(404, {"code": "STADIUM_NOT_FOUND", "message": f"없는 경기장 ID입니다: {sid}"})
            with LOCK:
                return self._send(200, parking_snapshot())
        if u.path == "/prediction":
            mid = (q.get("match_id") or [""])[0]
            ticket = q["ticket_count"][0] if "ticket_count" in q else None
            return self._send(*forecast(mid, ticket))
        if u.path == "/demo/matches":
            return self._send(200, {"matches": [{"match_id": k, **v} for k, v in MATCHES.items()]})
        self._send(404, {"code": "NOT_FOUND", "message": "없는 경로입니다."})

    def do_POST(self):
        u = urlparse(self.path)
        try:
            body = self._json_body()
        except (ValueError, UnicodeDecodeError):
            return self._send(400, {"code": "INVALID_JSON", "message": "요청 본문이 JSON 형식이 아닙니다."})
        if u.path == "/parking/events":
            return self._send(*apply_event(body))
        if u.path == "/demo/reset":
            preset = body.get("preset", "default")
            if preset not in PRESETS:
                return self._send(400, {"message": "없는 프리셋입니다."})
            reset(preset)
            FORECASTS.clear()
            return self._send(200, {"ok": True, "preset": preset})
        if u.path == "/demo/fail":
            FAIL["on"] = bool(body.get("on"))
            return self._send(200, {"fail": FAIL["on"]})
        self._send(404, {"code": "NOT_FOUND", "message": "없는 경로입니다."})

    def log_message(self, fmt, *args):
        print(f"[{now_iso()}] {self.command} {self.path} -> {args[1] if len(args) > 1 else ''}")


if __name__ == "__main__":
    reset("default")
    host = "0.0.0.0" if LAN else "127.0.0.1"
    print(f"이 PC: http://localhost:{PORT}/visitor.html  (운영 탭: #ops · 메모리 저장 · AWS 미연결)")
    if LAN:
        ip = lan_ip()
        print(f"휴대폰(같은 Wi-Fi): http://{ip}:{PORT}/visitor.html" if ip else "LAN 주소를 찾지 못했어요. ipconfig로 IPv4 주소를 확인하세요.")
    ThreadingHTTPServer((host, PORT), Handler).serve_forever()
