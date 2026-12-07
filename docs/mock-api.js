/* GitHub Pages용 브라우저 내 API (demo/server.py와 같은 규칙).
 * 서버가 없을 때 fetch('parking' ...) 요청을 이 파일이 가로채 처리합니다.
 * 상태는 이 브라우저의 localStorage에 저장돼 같은 브라우저의 탭끼리(운영 콘솔 ↔ 관람객 화면) 공유됩니다.
 * 다른 기기·다른 사람과는 공유되지 않습니다. demo/server.py로 열면 config.js가 realApi=true를 주고 이 파일은 꺼집니다.
 */
(function () {
  if (window.APP_CONFIG && window.APP_CONFIG.realApi) return;
  const STORE_KEY = 'parkingDemoState_v1';
  const STADIUM_ID = 'DJWC';
  const CAPACITY = { P1: 500, P2: 450, P3: 400, P4: 407 };
  const BASE_OCCUPIED = 527;
  const CAR_FACTOR = 1 - 0.128 - 0.005 - 0.10;
  const PRESETS = {
    default: { P1: 470, P2: 350, P3: 240, P4: 387 },
    p4_full: { P1: 470, P2: 350, P3: 240, P4: 407 },
    p3_empty: { P1: 470, P2: 350, P3: 0, P4: 387 },
  };
  const MATCHES = {
    '2027_001': { label: '가상 경기 1 · 토 14:00 · 홈 개막전', ref_attendance: 18590 },
    '2027_002': { label: '가상 경기 2 · 수 19:30 · 주중 경기', ref_attendance: 6000 },
    '2027_003': { label: '가상 경기 3 · 일 16:30 · 주말 경기', ref_attendance: 10342 },
  };
  let STATE = {}, EVENTS = {}, FORECASTS = {}, FAIL = false;

  const nowIso = () => new Date().toISOString();
  const levelOf = (occ, cap) => occ * 10 >= cap * 9 ? '혼잡' : occ * 10 >= cap * 7 ? '보통' : '여유';

  function reset(preset) {
    STATE = {}; EVENTS = {}; FAIL = false;
    for (const [k, v] of Object.entries(PRESETS[preset])) STATE[k] = { occupied: v, updated_at: nowIso() };
  }
  function load() {
    try {
      const s = JSON.parse(localStorage.getItem(STORE_KEY));
      if (s && s.STATE) { ({ STATE, EVENTS, FORECASTS, FAIL } = s); return; }
    } catch (e) { /* 저장값이 깨졌으면 초기화 */ }
    reset('default'); FORECASTS = {}; save();
  }
  function save() {
    try { localStorage.setItem(STORE_KEY, JSON.stringify({ STATE, EVENTS, FORECASTS, FAIL })); } catch (e) { /* 저장 불가 시 탭 메모리만 사용 */ }
  }
  function lotView(id) {
    const cap = CAPACITY[id], occ = STATE[id].occupied;
    return { parking_id: id, capacity: cap, occupied: occ, available: cap - occ,
      rate: Math.round(occ / cap * 10000) / 10000, level: levelOf(occ, cap), updated_at: STATE[id].updated_at };
  }
  function snapshot() {
    const lots = Object.keys(CAPACITY).map(lotView);
    const cap = lots.reduce((s, l) => s + l.capacity, 0), occ = lots.reduce((s, l) => s + l.occupied, 0);
    return { stadium_id: STADIUM_ID, lots,
      total: { capacity: cap, occupied: occ, available: cap - occ, rate: Math.round(occ / cap * 10000) / 10000, level: levelOf(occ, cap) },
      updated_at: lots.map(l => l.updated_at).sort().pop() };
  }

  function applyEvent(b) {
    const eventId = String(b.event_id || '').trim(), lot = String(b.parking_id || '').trim(), type = String(b.type || '').trim().toUpperCase();
    if (!lot || !type) return [400, { code: 'MISSING_FIELD', message: '구역과 입/출차를 선택하세요.' }];
    if (!eventId) return [400, { code: 'MISSING_FIELD', message: '이벤트 ID가 없습니다.' }];
    if (!(lot in CAPACITY)) return [400, { code: 'INVALID_PARKING_ID', message: `없는 주차장 ID입니다: ${lot}` }];
    if (type !== 'IN' && type !== 'OUT') return [400, { code: 'INVALID_TYPE', message: '입출차 구분은 IN 또는 OUT이어야 합니다.' }];
    if (EVENTS[eventId]) {
      if (EVENTS[eventId].parking_id === lot && EVENTS[eventId].type === type)
        return [200, { result: 'DUPLICATE', duplicate: true, message: '중복 이벤트 — 무시됨 (값 변경 없음)', ...lotView(lot) }];
      return [409, { code: 'EVENT_ID_CONFLICT', message: '이미 다른 내용으로 처리된 이벤트 ID입니다. 새 이벤트 ID로 보내세요.' }];
    }
    const cap = CAPACITY[lot], occ = STATE[lot].occupied;
    if (type === 'IN' && occ >= cap) return [409, { code: 'LOT_FULL', message: '만차 구역 — 반영 불가', ...lotView(lot) }];
    if (type === 'OUT' && occ <= 0) return [409, { code: 'LOT_EMPTY', message: '주차된 차량이 없는 구역 — 출차 반영 불가', ...lotView(lot) }];
    const before = levelOf(occ, cap);
    STATE[lot] = { occupied: occ + (type === 'IN' ? 1 : -1), updated_at: nowIso() };
    EVENTS[eventId] = { parking_id: lot, type };
    const v = lotView(lot);
    const p = { result: 'APPLIED', duplicate: false, event_id: eventId, message: `${lot} ${type === 'IN' ? '입차' : '출차'} 반영`, ...v };
    if (v.level !== before) {
      p.level_changed = { from: before, to: v.level };
      if (v.level === '혼잡') p.alert_preview = `[대전월드컵경기장] ${lot} 주차장이 혼잡합니다 (잔여 ${v.available}면). 여유 구역이나 대중교통을 이용해 주세요.`;
    }
    return [200, p];
  }

  function forecast(mid, raw) {
    if (!mid) return [400, { code: 'MISSING_FIELD', message: '경기를 선택하세요.' }];
    if (!(mid in MATCHES)) return [404, { code: 'MATCH_NOT_FOUND', message: `없는 경기 ID입니다: ${mid}` }];
    if (raw === null) return FORECASTS[mid] ? [200, FORECASTS[mid]] : [404, { code: 'NO_FORECAST', message: '아직 이 경기의 예측이 없습니다.' }];
    const s = raw.trim().replace(/,/g, '');
    if (s === '') return [400, { code: 'INVALID_TICKET_COUNT', message: '예매 수를 입력하세요.' }];
    if (!/^-?\d+$/.test(s)) return [400, { code: 'INVALID_TICKET_COUNT', message: '예매 수는 숫자로 입력하세요.' }];
    const t = parseInt(s, 10);
    if (t < 0) return [400, { code: 'INVALID_TICKET_COUNT', message: '예매 수는 0 이상이어야 합니다.' }];
    const cap = 1757, cars = Math.floor(t * CAR_FACTOR / 3 + 0.5), demand = cars + BASE_OCCUPIED, level = levelOf(demand, cap);
    const message = level === '혼잡' ? '주차 혼잡이 예상됩니다. 도시철도 1호선 월드컵경기장역 등 대중교통이나 주변 주차장 이용을 권장합니다.'
      : level === '보통' ? '주차장이 붐빌 수 있습니다. 경기 시작 1시간 전까지 도착을 권장합니다.' : '주차 여유가 있을 것으로 예상됩니다.';
    const r = { match_id: mid, match_label: MATCHES[mid].label, ticket_count: t, expected_cars: cars, expected_demand: demand,
      capacity: cap, expected_rate: Math.round(demand / cap * 10000) / 10000, shortage: Math.max(0, demand - cap), level, message,
      alert_preview: level === '혼잡' ? `[대전하나시티즌] ${MATCHES[mid].label} 주차 혼잡 예상 (예상 ${demand.toLocaleString('ko-KR')}대 / ${cap.toLocaleString('ko-KR')}면). 대중교통 이용을 권장합니다.` : null,
      assumption: '예상 차량 = 예매 수 × 0.767 ÷ 3, 수요 = 차량 + 평시 527대 [가정]', created_at: nowIso() };
    FORECASTS[mid] = r;
    return [200, r];
  }

  function route(method, url, body) {
    const u = new URL(url, location.href), q = u.searchParams, path = u.pathname.replace(/^.*\/(?=(parking|prediction|demo)(\/|$))/, '/');
    if (method === 'GET' && path === '/parking') {
      if (FAIL) return [503, { code: 'SERVICE_UNAVAILABLE', message: '조회 API 장애 (시뮬레이션)' }];
      const sid = q.get('stadium_id') || '';
      if (!sid) return [400, { code: 'MISSING_FIELD', message: '경기장 ID가 필요합니다.' }];
      if (sid !== STADIUM_ID) return [404, { code: 'STADIUM_NOT_FOUND', message: `없는 경기장 ID입니다: ${sid}` }];
      return [200, snapshot()];
    }
    if (method === 'GET' && path === '/prediction') return forecast(q.get('match_id') || '', q.has('ticket_count') ? q.get('ticket_count') : null);
    if (method === 'GET' && path === '/demo/matches') return [200, { matches: Object.entries(MATCHES).map(([k, v]) => ({ match_id: k, ...v })) }];
    if (method === 'POST' && path === '/parking/events') return applyEvent(body);
    if (method === 'POST' && path === '/demo/reset') { const p = body.preset || 'default'; if (!PRESETS[p]) return [400, { message: '없는 프리셋입니다.' }]; reset(p); FORECASTS = {}; return [200, { ok: true, preset: p }]; }
    if (method === 'POST' && path === '/demo/fail') { FAIL = !!body.on; return [200, { fail: FAIL }]; }
    return null;
  }

  load();
  const realFetch = window.fetch.bind(window);
  window.fetch = async function (input, init = {}) {
    const url = typeof input === 'string' ? input : input.url;
    const method = (init.method || 'GET').toUpperCase();
    let body = {};
    try { body = init.body ? JSON.parse(init.body) : {}; } catch (e) { return new Response(JSON.stringify({ code: 'INVALID_JSON', message: '요청 본문이 JSON 형식이 아닙니다.' }), { status: 400 }); }
    load();                       // 다른 탭이 바꾼 상태를 먼저 읽음
    const r = route(method, url, body);
    if (!r) return realFetch(input, init);
    if (method !== 'GET' || url.includes('ticket_count')) save();
    await new Promise(res => setTimeout(res, 30)); // 네트워크 지연 흉내
    return new Response(JSON.stringify(r[1]), { status: r[0], headers: { 'Content-Type': 'application/json' } });
  };
})();
