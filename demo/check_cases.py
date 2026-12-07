"""성공 기준 N1~N5 · E1~E7 자동 확인 (로컬 데모 서버 대상).

실행: 서버를 켠 뒤  python check_cases.py
결과: 표준 출력 표 + check_result.json (확인 시각 포함)
N3(화면 반영 ≤ 5초)는 브라우저에서 확인하므로 여기서는 API 응답 시간만 잽니다.
"""
import json
import time
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta
from pathlib import Path

BASE = "http://127.0.0.1:8770"
KST = timezone(timedelta(hours=9))


def req(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": "application/json"} if data else {})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(r) as res:
            status, payload = res.status, json.loads(res.read())
    except urllib.error.HTTPError as e:
        status, payload = e.code, json.loads(e.read() or b"{}")
    return status, payload, (time.perf_counter() - t0) * 1000


def lot(pid):
    _, snap, _ = req("GET", "/parking?stadium_id=DJWC")
    return next(l for l in snap["lots"] if l["parking_id"] == pid)


def ev(eid, pid, typ):
    return req("POST", "/parking/events", {"event_id": eid, "parking_id": pid, "type": typ})


results = []


def record(cid, cond, expected, observed, passed):
    results.append({"id": cid, "condition": cond, "expected": expected, "observed": observed,
                    "pass": passed})


def run():
    # N1
    req("POST", "/demo/reset", {"preset": "default"})
    before = lot("P3")
    time.sleep(0.05)
    s, p, ms = ev("N1-001", "P3", "IN")
    record("N1", "P3(240/400) 입차 1건", "241대 · 잔여 159면 · 여유 · 갱신 시각 변경",
           f"HTTP {s} · {p['occupied']}대 · 잔여 {p['available']}면 · {p['level']} · 갱신 {before['updated_at']}→{p['updated_at']}",
           s == 200 and p["occupied"] == 241 and p["available"] == 159 and p["level"] == "여유"
           and p["updated_at"] != before["updated_at"])

    # N2: P2 350 → 405
    req("POST", "/demo/reset", {"preset": "default"})
    changed = None
    for i in range(55):
        s, p, _ = ev(f"N2-{i:03d}", "P2", "IN")
        if p.get("level_changed"):
            changed = (p["occupied"], p["level_changed"], bool(p.get("alert_preview")))
    record("N2", "P2(350/450)에 입차 55건 → 405대", "405대에서 보통 → 혼잡 전환, 알림 미리보기",
           f"HTTP {s} · {p['occupied']}대 · {p['level']} · 전환 시점 {changed[0]}대 {changed[1]['from']}→{changed[1]['to']} · 알림 미리보기 {'있음' if changed[2] else '없음'}" if changed else f"전환 없음 · {p}",
           bool(changed) and changed[0] == 405 and changed[1]["to"] == "혼잡" and changed[2])

    # N3 (API 부분)
    req("POST", "/demo/reset", {"preset": "default"})
    times = []
    for i in range(20):
        _, _, ms1 = ev(f"N3-{i:03d}", "P1", "IN" if i % 2 == 0 else "OUT")
        _, _, ms2 = req("GET", "/parking?stadium_id=DJWC")
        times.append(ms1 + ms2)
    record("N3", "입차 후 조회 20회 (API 왕복만)", "≤ 5초 (화면 갱신 주기 2초 포함)",
           f"이벤트+조회 왕복 최대 {max(times):.1f}ms · 화면 반영은 브라우저 확인 필요",
           max(times) < 5000)

    # N4, N5
    for cid, t, exp_cars, exp_dem, exp_level in (("N4", "15000", 3835, 4362, "혼잡"), ("N5", "3000", 767, 1294, "보통")):
        s, p, _ = req("GET", f"/prediction?match_id=2027_001&ticket_count={t}")
        record(cid, f"예매 수 {int(t):,} 입력", f"차량 {exp_cars:,} · 수요 {exp_dem:,} · {exp_level}",
               f"HTTP {s} · 차량 {p['expected_cars']:,} · 수요 {p['expected_demand']:,} · {p['expected_rate']*100:.1f}% · 부족 {p['shortage']:,}면 · {p['level']}",
               s == 200 and p["expected_cars"] == exp_cars and p["expected_demand"] == exp_dem and p["level"] == exp_level)

    # E1
    req("POST", "/demo/reset", {"preset": "default"})
    b = lot("P1")["occupied"]
    outs = [ev("EVT-DUP-001", "P1", "IN") for _ in range(3)]
    a = lot("P1")["occupied"]
    record("E1", "같은 event_id 3회 전송", "1회만 반영(+1대), 나머지 중복 무시",
           f"응답 {[o[1].get('result') for o in outs]} · P1 {b}→{a}대",
           a == b + 1 and [o[1].get("result") for o in outs] == ["APPLIED", "DUPLICATE", "DUPLICATE"])

    # E2
    req("POST", "/demo/reset", {"preset": "default"})
    snap_b = req("GET", "/parking?stadium_id=DJWC")[1]["total"]["occupied"]
    s1, p1, _ = req("POST", "/parking/events", {"event_id": "E2-001", "type": "IN"})
    s2, p2, _ = req("POST", "/parking/events", {"event_id": "E2-002", "parking_id": "P1"})
    s3, p3, _ = req("POST", "/parking/events", {"event_id": "E2-003", "parking_id": "P9", "type": "IN"})
    snap_a = req("GET", "/parking?stadium_id=DJWC")[1]["total"]["occupied"]
    record("E2", "주차장 누락 / 입출차 누락 / 없는 주차장 P9", "400 · 안내 문구 · 값 변경 없음",
           f"{s1} '{p1['message']}' / {s2} '{p2['message']}' / {s3} {p3['code']} · 전체 {snap_b}→{snap_a}대",
           (s1, s2, s3) == (400, 400, 400) and snap_a == snap_b)

    # E3
    req("POST", "/demo/reset", {"preset": "p4_full"})
    s, p, _ = ev("E3-001", "P4", "IN")
    record("E3", "만차(P4 407/407)에 입차", "409 · 만차 구역 — 반영 불가 · 407 유지",
           f"HTTP {s} · {p['code']} '{p['message']}' · P4 {lot('P4')['occupied']}대",
           s == 409 and p["code"] == "LOT_FULL" and lot("P4")["occupied"] == 407)

    # E4
    req("POST", "/demo/reset", {"preset": "p3_empty"})
    s, p, _ = ev("E4-001", "P3", "OUT")
    record("E4", "0대 구역(P3)에 출차", "409 · 음수가 되지 않음",
           f"HTTP {s} · {p['code']} · P3 {lot('P3')['occupied']}대",
           s == 409 and lot("P3")["occupied"] == 0)

    # E5
    outs = [req("GET", f"/prediction?match_id=2027_002&ticket_count={v}") for v in ("", "-5", "abc")]
    req("POST", "/demo/reset", {"preset": "default"})  # 예측 저장 초기화
    s_lookup, _, _ = req("GET", "/prediction?match_id=2027_002")
    record("E5", "예매 수 빈칸 / -5 / abc", "400 · 입력 오류 문구 · 예측 결과 없음",
           " / ".join(f"{o[0]} '{o[1]['message']}'" for o in outs) + f" · 이후 관람객 조회 {s_lookup}(예측 없음)",
           all(o[0] == 400 for o in outs) and s_lookup == 404)

    # E6 (API 부분: 503 응답. 배너는 브라우저 확인)
    req("POST", "/demo/fail", {"on": True})
    s, p, _ = req("GET", "/parking?stadium_id=DJWC")
    req("POST", "/demo/fail", {"on": False})
    s_after, _, _ = req("GET", "/parking?stadium_id=DJWC")
    record("E6", "조회 API 장애 시뮬레이션", "API 5xx → 화면은 마지막 정상 값 + '○분 전 데이터' 배너",
           f"장애 중 HTTP {s} · 해제 후 HTTP {s_after} · 배너는 브라우저 확인 필요",
           s == 503 and s_after == 200)

    # E7 (토스페이먼츠 멱등키 사례에서 추가: 같은 ID · 다른 내용)
    req("POST", "/demo/reset", {"preset": "default"})
    ev("E7-001", "P1", "IN")
    b = lot("P2")["occupied"]
    s, p, _ = ev("E7-001", "P2", "IN")
    record("E7", "같은 event_id를 다른 주차장(P2)으로 재사용", "409 · 다른 내용 감지 · P2 값 변경 없음",
           f"HTTP {s} · {p['code']} · P2 {b}→{lot('P2')['occupied']}대",
           s == 409 and p["code"] == "EVENT_ID_CONFLICT" and lot("P2")["occupied"] == b)

    # E8 (멱등키 사례: 서로 다른 요청 A·B가 같은 마지막 자리)
    import threading
    req("POST", "/demo/reset", {"preset": "p4_full"})
    ev("E8-PREP", "P4", "OUT")  # 406/407 → 마지막 1면
    outs = []
    barrier = threading.Barrier(2)

    def worker(eid):
        barrier.wait()
        outs.append(ev(eid, "P4", "IN")[:2])
    ts = [threading.Thread(target=worker, args=(f"E8-{c}",)) for c in "AB"]
    [t.start() for t in ts]
    [t.join() for t in ts]
    codes = sorted(o[0] for o in outs)
    record("E8", "P4 잔여 1면에 서로 다른 입차 A·B 동시 전송", "한 건만 반영(200), 다른 한 건은 409 만차 · 407 초과 없음",
           f"응답 {codes} · P4 {lot('P4')['occupied']}대",
           codes == [200, 409] and lot("P4")["occupied"] == 407)

    req("POST", "/demo/reset", {"preset": "default"})


if __name__ == "__main__":
    run()
    stamp = datetime.now(KST).isoformat(timespec="seconds")
    for r in results:
        print(f"{'PASS' if r['pass'] else 'FAIL'}  {r['id']:<3} {r['condition']}\n      기대: {r['expected']}\n      관찰: {r['observed']}")
    print(f"\n{sum(r['pass'] for r in results)}/{len(results)} 통과 · 확인 {stamp}")
    Path(__file__).with_name("check_result.json").write_text(
        json.dumps({"checked_at": stamp, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
