"""투자경고 트래커 data.json 생성.

실행: python build.py  → 같은 폴더에 data.json 생성
자료: KRX KIND(시장경보 목록·공시 원문), 네이버 금융(일별 종가·지수)
"""
import datetime as dt, json, re, sys
from pathlib import Path
import kind

HERE = Path(__file__).parent
KST = dt.timezone(dt.timedelta(hours=9))
# 주말 외 KRX 휴장일 (필요하면 추가)
HOLIDAYS = {"2026-12-25", "2026-12-31", "2027-01-01", "2027-02-08", "2027-02-09", "2027-03-01",
            "2027-05-05", "2027-05-13", "2027-06-03", "2027-08-16", "2027-09-14", "2027-09-15",
            "2027-09-16", "2027-10-04", "2027-10-11", "2027-12-31"}
R5, R15, LB = 1.6, 2.0, 15

def D(s): return dt.date.fromisoformat(s)

# ---------- 거래일 달력 ----------
class Cal:
    def __init__(self, past):
        self.past = past  # 과거 시장 거래일 목록(오름차순)
        self.ps = set(past)
    def is_td(self, d):
        if d <= self.past[-1]:
            return d in self.ps
        x = D(d)
        return x.weekday() < 5 and d not in HOLIDAYS
    def next(self, d, n=1):
        x = D(d)
        while n:
            x += dt.timedelta(1)
            if self.is_td(x.isoformat()):
                n -= 1
        return x.isoformat()
    def prev(self, d):
        x = D(d)
        while True:
            x -= dt.timedelta(1)
            if self.is_td(x.isoformat()):
                return x.isoformat()

# ---------- 종목 시세 ----------
_px = {}
def prices(code):
    if code not in _px:
        _px[code] = kind.daily_closes(code, 320)
    return _px[code]

def close_on(px, d):
    for x in px:
        if x[0] == d:
            return x[1]
    return None

def close_onbefore(px, d):
    r = None
    for x in px:
        if x[0] <= d:
            r = x[1]
    return r

def tick_up(p):
    """'초과'를 표시용 호가 단위로 올리지 않고 원 가격 그대로 둔다 (op로 구분)."""
    return p

# ---------- 지정예고 후보 (공시 전 계산) ----------
def scan_candidates(trade_date, nxt, exclude, cal, intraday=False):
    """전 종목 중 다음 거래일 종가로 투자경고 지정예고 요건(5일 +60% / 15일 +100%)에 닿을 수 있는 종목."""
    from concurrent.futures import ThreadPoolExecutor
    stocks = kind.all_stocks()
    top100 = {s["code"] for s in sorted(stocks, key=lambda s: -s["cap"])[:100]}
    targets = [s for s in stocks if s["code"] not in exclude and s["code"] not in top100]
    def get(s):
        try:
            return s, kind.daily_closes(s["code"], 30)
        except Exception:
            return s, []
    with ThreadPoolExecutor(16) as ex:
        res = list(ex.map(get, targets))
    out = []
    for s, px_full in res:
        px = [(d, c) for d, c, v in px_full if d <= trade_date and v > 0]
        if len(px) < 16 or px[-1][0] != trade_date:
            continue  # 신규상장 · 거래정지
        close = px[-1][1]; prev = px[-2][1]
        h = px[:-1] if intraday else px   # 장중이면 오늘이 판단일, 아니면 다음 거래일
        judge = trade_date if intraday else nxt
        b5, b15 = h[-5][1], h[-15][1]   # 판단일 기준 5일 전날 · 15일 전날 종가
        conds = [
            {"name": "단기급등", "base_date": h[-5][0], "base": b5, "mult": 1.6, "price": b5 * 1.6, "acct": False},
            {"name": "중장기급등", "base_date": h[-15][0], "base": b15, "mult": 2.0, "price": b15 * 2.0, "acct": False},
            {"name": "단기상승·불건전", "base_date": h[-5][0], "base": b5, "mult": 1.45, "price": b5 * 1.45, "acct": True},
            {"name": "중장기상승·불건전", "base_date": h[-15][0], "base": b15, "mult": 1.75, "price": b15 * 1.75, "acct": True},
        ]
        main_c = min((c for c in conds if not c["acct"]), key=lambda c: c["price"])
        acct_c = min((c for c in conds if c["acct"]), key=lambda c: c["price"])
        gap, agap = main_c["price"] / close - 1, acct_c["price"] / close - 1
        if gap > 0.30 and agap > 0.30 and close / b5 < 1.2 and close / b15 < 1.3:
            continue  # 상한가로도 못 닿고, 최근 많이 오른 종목도 아님
        # 앞으로 5거래일 각각의 예고 기준가 (그 사이 거래정지 없다고 가정)
        ahead, d = [], judge
        for k in range(5):
            p60, p100 = h[-5 + k][1] * 1.6, h[-15 + k][1] * 2.0
            p45, p75 = h[-5 + k][1] * 1.45, h[-15 + k][1] * 1.75
            ahead.append({"date": d, "price": min(p60, p100), "acct": min(p45, p75)})
            d = cal.next(d)
        out.append({"name": s["name"], "code": s["code"], "market": s["market"], "judge": judge,
                    "close": close, "chg": close / prev - 1,
                    "r5": close / b5 - 1, "r15": close / b15 - 1,
                    "price": main_c["price"], "block": main_c["name"], "gap": gap,
                    "acct_price": acct_c["price"], "acct_block": acct_c["name"], "acct_gap": agap,
                    "conds": conds, "ahead": ahead, "closes": [list(p) for p in px[-16:]]})
    out.sort(key=lambda c: (c["gap"] > 0.30, c["gap"] if c["gap"] <= 0.30 else c["acct_gap"]))
    return out

def release_mult(name, start):
    """투자경고 지정 공시의 '해제요건'에서 (5일 배수, 15일 배수). 불건전 유형은 45%/75%."""
    d0 = D(start)
    key = re.sub(r"\s+", "", name)
    for back in range(1, 6):
        d = (d0 - dt.timedelta(back)).isoformat()
        if D(d).weekday() >= 5: continue
        for x in kind.day_disclosures(d):
            t = x["title"].replace(" ", "")
            if "투자경고종목지정" in t and "예고" not in t and "해제" not in t and re.sub(r"\s+", "", x["name"]) == key:
                try:
                    tx = kind.disclosure_text(x["acptno"])
                except Exception as e:
                    print("지정 공시 실패:", name, e, file=sys.stderr); return R5, R15
                m5 = re.search(r"5일 전날\(T-5\)의 종가보다\s*(\d+)%", tx)
                m15 = re.search(r"15일 전날\(T-15\)의 종가보다\s*(\d+)%", tx)
                if m5 and m15:
                    return 1 + int(m5.group(1)) / 100, 1 + int(m15.group(1)) / 100
    return R5, R15

# ---------- 해제 계산 ----------
def release_calc(px, cal, start, judge, today, r5=R5, r15=R15):
    """판단일 judge 기준 해제 요건. px는 종목 실제 거래일 종가(오늘까지)."""
    dates = [x[0] for x in px]
    closes = [x[1] for x in px]
    # judge가 몇 번째 종목 거래일인지: 오늘 이후는 시장 거래일로 가정
    if judge <= today:
        j = dates.index(judge)
        def back(n):
            k = j - n
            return closes[k] if k >= 0 else None
        prior = closes[max(0, j - (LB - 1)):j]
        complete = True
    else:
        fut = 0; d = today
        while d < judge:
            d = cal.next(d); fut += 1
        j = len(dates) - 1 + fut  # 가상의 인덱스
        def back(n):
            k = j - n
            return closes[k] if 0 <= k < len(closes) else None
        lo = j - (LB - 1)
        prior = [closes[k] for k in range(max(0, lo), min(j, len(closes)))]
        complete = j - 1 <= len(closes) - 1 and lo >= 0
    p5, p15 = back(5), back(15)
    lim5 = p5 * r5 if p5 else None
    lim15 = p15 * r15 if p15 else None
    n5, n15 = f"5일 +{round((r5 - 1) * 100)}%", f"15일 +{round((r15 - 1) * 100)}%"
    max14 = max(prior) if prior else None
    cands = [(v, n, op) for v, n, op in ((lim5, n5, "미만"), (lim15, n15, "미만"), (max14, "15일 최고가", "이하")) if v]
    if not cands:
        return {"date": judge, "p5": p5, "p15": p15, "lim5": lim5, "lim15": lim15, "max14": max14,
                "op": None, "max14_complete": complete, "price": None, "binding": None}
    v, n, op = min(cands, key=lambda c: (c[0], c[2] == "미만"))
    return {"date": judge, "p5": p5, "p15": p15, "lim5": lim5, "lim15": lim15, "max14": max14, "r5": r5, "r15": r15,
            "op": op, "max14_complete": complete, "price": v, "binding": n}

def met(c, close):
    ok = True
    if c["lim5"] is not None: ok &= close < c["lim5"]
    if c["lim15"] is not None: ok &= close < c["lim15"]
    if c["max14"] is not None: ok &= close <= c["max14"]
    return ok

def nth_trade_day(px, cal, start, n, today):
    """start를 1일째로 종목 거래일 기준 n일째 날짜 (미래는 시장 거래일 가정)."""
    ds = [x[0] for x in px if x[0] >= start]
    if len(ds) >= n:
        return ds[n - 1]
    d = ds[-1] if ds else cal.prev(start)
    left = n - len(ds)
    return cal.next(max(d, today), left) if left else d

# ---------- 공시 조건 파서 ----------
NUM = r"(\d+(?:\.\d+)?)"
def parse_blocks(text):
    """'[1] 단기급등(...)' 블록과 ①~⑥ 조건 문장."""
    body = text
    m = re.search(r"(지정여부|재지정여부)(.*?)(\* 투자경고종목|근거규정)", text, re.S)
    if m:
        body = m.group(2)
    lines = []
    for l in body.split("\n"):
        l = l.strip().strip("|").strip()
        # 표 칸 구분 제거
        l = re.sub(r"\s*\|\s*", " ", l).strip()
        if l:
            lines.append(l)
    txt = " ".join(lines)
    txt = re.sub(r"\s+", " ", txt)
    parts = re.split(r"(\[\d\])", txt)
    blocks = []
    if len(parts) == 1:
        blocks.append(("재지정", parts[0]))
    else:
        for i in range(1, len(parts), 2):
            body = parts[i + 1]
            if "다음 사항" not in body[:40]:
                continue  # 사유란의 '[1]중 ③에 해당' 같은 참조 문구
            nm = re.match(r"\s*([^(]+?)\s*\(", body)
            blocks.append((nm.group(1).strip() if nm else parts[i], body))
    out = []
    for name, body in blocks:
        conds = [c.strip() for c in re.split(r"[①②③④⑤⑥]", body)[1:]]
        out.append((name, conds))
    return out

def cond_price(c, ctx):
    """조건 문장 → (가격, op, 설명) / ('acct',) / ('skip',) / None(해석 불가)"""
    px, j, idx, mkt_idx = ctx["px"], ctx["j"], ctx["idx"], ctx["market"]
    closes = ctx["closes"]
    def back(n):
        k = j - n
        return closes[k] if 0 <= k < len(closes) else None
    if "시가총액 순위" in c:
        return ("skip",)
    if "계좌" in c or "관여율" in c or "어느 하나에 해당" in c:
        return ("acct",)
    m = re.search(r"(\d+)일 전(?:날|일)\(T-\d+\)(?:의)? 종가(?:보다|대비) ?" + NUM + r"% ?이상 상승", c)
    if m and "지수" not in c:
        n, r = int(m.group(1)), float(m.group(2)) / 100
        b = back(n)
        if b is None: return None
        return (b * (1 + r), "이상", f"{n}일 전 {b:,.0f}원 대비 +{m.group(2)}%")
    m = re.search(r"(\d+)일 전날\(T-\d+\)을 기준으로 한 해당종목의 주가상승률이 같은 기간 [가-힣 ]*?지수(?:\([^)]*\))? ?상승률의 " + NUM + r" ?배 ?이상", c)
    if m:
        n, k = int(m.group(1)), float(m.group(2))
        b = back(n)
        ib = idx_back(ctx, n)
        if b is None or ib is None: return None
        ri = ctx["idx_now"] / ib - 1
        lab = "지수(업종지수는 시장지수로 대신)" if "업종" in c else "지수"
        return (b * (1 + k * ri), "이상", f"{lab} 상승률 {ri*100:.1f}%의 {m.group(2).rstrip('0').rstrip('.')}배")
    if "최근 15일 종가중 가장 높은 가격" in c or "최근 15일 종가중 최고가" in c:
        prior = closes[max(0, j - 14):j]
        if len(prior) < 14 and j - 14 < 0:
            pass
        mx = max(prior)
        return (mx, "초과", f"직전 14일 최고 {mx:,.0f}원 초과")
    m = re.search(r"지정 전일\((\d{1,2})월 (\d{1,2})일\)", c)
    if m:
        d = ctx["date_of"](int(m.group(1)), int(m.group(2)))
        v = close_on(px, d) or close_onbefore(px, d)
        return (v, "초과", f"지정 전일 종가 {v:,.0f}원 초과") if v else None
    m = re.search(r"해제 전일\((\d{1,2})월 (\d{1,2})일\)", c)
    if m:
        d = ctx["date_of"](int(m.group(1)), int(m.group(2)))
        v = close_on(px, d) or close_onbefore(px, d)
        return (v, "초과", f"해제 전일 종가 {v:,.0f}원 초과") if v else None
    m = re.search(r"1년간 초과 주가상승률이 " + NUM + r"% ?이상", c)
    if m:
        r = float(m.group(1)) / 100
        ya = (D(ctx["judge"]) - dt.timedelta(365)).isoformat()
        b = close_onbefore(px, ya)
        ib = close_onbefore(ctx["idx_px"], ya)
        if not b or not ib: return None
        ri = ctx["idx_now"] / ib - 1
        return (b * (1 + r + ri), "이상", f"1년 전 {b:,.0f}원 대비 +{m.group(1)}%p 초과상승")
    return None

def idx_back(ctx, n):
    """판단일 T 기준 n 거래일 전 지수 종가 (시장 달력)."""
    d = ctx["judge"]
    for _ in range(n):
        d = ctx["cal"].prev(d)
    return close_onbefore(ctx["idx_px"], d)

def designation_prices(text, px, cal, judge, today, market, idx_px):
    dates = [x[0] for x in px]
    closes = [x[1] for x in px]
    fut = 0; d = today
    while d < judge:
        d = cal.next(d); fut += 1
    j = len(closes) - 1 + fut
    def date_of(mo, dy):
        y = D(judge).year
        cand = dt.date(y, mo, dy)
        if cand > D(judge): cand = dt.date(y - 1, mo, dy)
        return cand.isoformat()
    ctx = {"px": px, "closes": closes, "j": j, "idx": None, "market": market, "idx_px": idx_px,
           "idx_now": idx_px[-1][1], "cal": cal, "judge": judge, "date_of": date_of}
    out = []
    for name, conds in parse_blocks(text):
        prices_, parts, acct, bad = [], [], False, False
        for c in conds:
            r = cond_price(c, ctx)
            if r is None:
                bad = True; parts.append("해석 못한 조건: " + c[:40]); continue
            if r[0] == "acct": acct = True; continue
            if r[0] == "skip": continue
            prices_.append((r[0], r[1], r[2])); parts.append(r[2])
        if bad or not prices_:
            out.append({"name": name, "price": None, "op": None, "why": None, "acct": True, "parts": parts})
            continue
        v, op, why = max(prices_, key=lambda p: (p[0], p[1] == "초과"))
        out.append({"name": name, "price": round(v, 2), "op": op, "why": why, "acct": acct, "parts": parts})
    return out

# ---------- 메인 ----------
def main():
    now = dt.datetime.now(KST)
    today_cal = now.date().isoformat()
    kospi = kind.daily_closes("KOSPI", 320)
    kosdaq = kind.daily_closes("KOSDAQ", 320)
    idx_of = {"코스피": [(d, c) for d, c, _ in kospi], "코스닥": [(d, c) for d, c, _ in kosdaq]}
    cal = Cal([x[0] for x in kospi])
    trade_date = kospi[-1][0]  # 마지막 종가 날짜
    nxt = cal.next(trade_date)
    since60 = (D(trade_date) - dt.timedelta(70)).isoformat()

    # 투자경고 목록 (지정·해제 이력)
    warn = kind.market_alerts(2, since60, today_cal)
    rows = []
    for w in warn:
        notice, start, end = (w["cols"] + ["", "", ""])[:3]
        code, mk = kind.stock_code(w["name"], w["isur"])
        if not code:
            print("코드 못 찾음:", w["name"], file=sys.stderr); continue
        rows.append({"name": w["name"], "code": code, "market": mk or w["market"], "notice": notice, "start": start, "end": end})
    # 같은 종목 여러 번이면 지정일 최신 것 우선
    rows.sort(key=lambda r: r["start"])

    active, released = [], []
    for r in rows:
        px_full = prices(r["code"])
        px = [(d, c) for d, c, v in px_full if d <= trade_date and v > 0]
        if r["end"] in ("-", ""):
            if not px: continue
            last_d, close = px[-1]
            halted = last_d < trade_date
            day_no = sum(1 for d, _ in px if d >= r["start"])
            first_judge = nth_trade_day(px, cal, r["start"], 10, trade_date)
            m5, m15 = release_mult(r["name"], r["start"])
            tj = None
            if last_d >= first_judge and not halted:
                tj = release_calc(px, cal, r["start"], last_d, trade_date, m5, m15)
                tj["met"] = met(tj, close)
                tj["release"] = cal.next(last_d) if tj["met"] else None
            nj_date = max(cal.next(trade_date), first_judge)
            nj = release_calc(px, cal, r["start"], nj_date, trade_date, m5, m15)
            nj["release"] = cal.next(nj_date)
            nj["need"] = (nj["price"] / close - 1) if nj["price"] else None
            prev = px[-2][1] if len(px) > 1 else None
            s_i = next(i for i, (d, _) in enumerate(px) if d >= r["start"]) if any(d >= r["start"] for d, _ in px) else len(px) - 1
            active.append({**r, "day_no": day_no, "close": close, "last_price_date": last_d,
                           "chg": (close / prev - 1) if prev else None, "first_judge": first_judge,
                           "vol": next((v for dd, c, v in reversed(px_full) if dd <= trade_date), 0), "today_judge": tj, "next_judge": nj, "halted": halted,
                           "closes": [list(x) for x in px[max(0, s_i - 16):]]})
        else:
            released.append(r)

    # 공시: 최근 30일치 지정예고 · 재지정예고
    pre, disc = [], []
    d = D(trade_date) - dt.timedelta(30)
    while d <= now.date():
        if d.weekday() < 5:
            disc += kind.day_disclosures(d.isoformat())
        d += dt.timedelta(1)
    active_codes = {a["code"]: a for a in active}
    latest = {}
    for x in disc:
        t = x["title"]
        if "투자경고종목 지정예고" in t or "재지정 예고" in t:
            nm = re.sub(r"\s+", "", x["name"])
            key = (nm, "재지정 예고" if "재지정" in t else "지정예고")
            if key not in latest or x["acptno"] > latest[key]["acptno"]:
                latest[key] = x
    reds = []  # 해제 후 재지정 감시
    for (nm, kd), x in latest.items():
        try:
            text = kind.disclosure_text(x["acptno"])
        except Exception as e:
            print("공시 본문 실패:", nm, e, file=sys.stderr); continue
        mlast = re.search(r"\((\d{4})년 (\d{1,2})월 (\d{1,2})일까지\)", text)
        if not mlast: continue
        last = dt.date(int(mlast.group(1)), int(mlast.group(2)), int(mlast.group(3))).isoformat()
        mstart = re.search(r"(\d{4})\.(\d{1,2})\.(\d{1,2})일\(1일간\)", text)
        start = dt.date(*map(int, mstart.groups())).isoformat() if mstart else x["date"]
        judge = max(nxt, cal.next(start))
        if judge > last: continue
        cname = re.search(r"1\. 대상종목\s*\|?\s*([^|\n]+)", text)
        name = cname.group(1).strip() if cname else x["name"]
        code, mk = kind.stock_code(name, x.get("isur", ""))
        if not code: continue
        a = active_codes.get(code)
        if a and a["start"] > x["date"]:
            continue  # 이미 투자경고로 지정됨
        if kd == "지정예고" and a:
            continue
        px_full = prices(code)
        px = [(dd, c) for dd, c, v in px_full if dd <= trade_date and v > 0]
        if not px: continue
        blocks = designation_prices(text, px, cal, judge, trade_date, mk, idx_of.get(mk, idx_of["코스피"]))
        if kd == "지정예고":
            for b in blocks:
                if b["name"] == "재지정": b["name"] = "지정요건"
        close = px[-1][1]; prev = px[-2][1] if len(px) > 1 else None
        left = 0; dd = judge
        while dd <= last:
            left += 1; dd = cal.next(dd)
        nb = [b for b in blocks if not b["acct"] and b["price"]]
        ab = [b for b in blocks if b["acct"] and b["price"]]
        best = min(nb, key=lambda b: b["price"]) if nb else None
        acc = min(ab, key=lambda b: b["price"]) if ab else None
        item = {"name": name, "code": code, "market": mk, "kind": kd, "notice": x["date"], "start": start,
                "judge": judge, "last": last, "left": left, "close": close, "chg": (close / prev - 1) if prev else None,
                "price": best["price"] if best else None, "op": best["op"] if best else None,
                "block": best["name"] if best else None, "why": best["why"] if best else None,
                "acct_price": acc["price"] if acc else None, "acct_block": acc["name"] if acc else None,
                "acct_op": acc["op"] if acc else None, "blocks": blocks,
                "gap": (best["price"] / close - 1) if best else None,
                "closes": [list(p) for p in px[-21:]]}
        pre.append(item)
        if kd == "재지정 예고":
            rel = next((r for r in reversed(released) if r["code"] == code), None)
            item2 = dict(item)
            item2["released_on"] = start
            item2["warn_start"] = rel["start"] if rel else None
            item2["conds"] = blocks[0]["parts"] if blocks else []
            reds.append(item2)
    pre.sort(key=lambda p: (p["gap"] is None, p["gap"] if p["gap"] is not None else 9))
    reds.sort(key=lambda p: p["start"], reverse=True)

    exclude = {a["code"] for a in active} | {p["code"] for p in pre}
    try:
        intraday = trade_date == today_cal and now.strftime("%H:%M") < "15:40"
        cand = scan_candidates(trade_date, nxt, exclude, cal, intraday)
    except Exception as e:  # 후보 스캔이 실패해도 나머지 데이터는 갱신
        print("후보 스캔 실패:", e, file=sys.stderr); cand = None
    # 지금 걸려 있는 다른 투자주의 유형(소수계좌 매수관여 과다 등) 표시
    attn = {}
    for w in kind.market_alerts(1, (D(trade_date) - dt.timedelta(10)).isoformat(), today_cal):
        typ, s_, e_ = (w["cols"] + ["", "", ""])[:3]
        if e_ >= trade_date and "지정예고" not in typ:
            attn.setdefault(re.sub(r"\s+", "", w["name"]), []).append(typ)
    for c in cand or []:
        c["attn"] = sorted(set(attn.get(re.sub(r"\s+", "", c["name"]), [])))

    since7 = (D(trade_date) - dt.timedelta(7)).isoformat()
    out = {"generated": now.strftime("%Y-%m-%d %H:%M"), "trade_date": trade_date, "next_trade_date": nxt,
           "active": sorted(active, key=lambda a: (a["halted"], not (a["today_judge"] or {}).get("met"), a["next_judge"]["date"], -(a["next_judge"]["need"] or -9))),
           "released": sorted([r for r in released if r["end"] >= since7], key=lambda r: r["end"], reverse=True),
           "released_since": since7, "pre": pre, "redesig": reds, "cand": cand,
           "rule": {"r5": R5, "r15": R15, "lookback": LB}}
    (HERE / "data.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"ok {trade_date}: 투자경고 {len(active)} · 해제후감시 {len(reds)} · 예고 {len(pre)} · 예고후보 {len(cand or [])}")

if __name__ == "__main__":
    main()
