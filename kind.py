"""KIND(한국거래소) · 네이버 금융에서 원자료를 가져오는 함수 모음."""
import json, re, time
from pathlib import Path
import requests
from bs4 import BeautifulSoup

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
KIND = "https://kind.krx.co.kr"
CACHE = Path(__file__).with_name("cache")
CACHE.mkdir(exist_ok=True)
S = requests.Session()
S.headers.update(UA)


_last = [0.0]
def _req(method, url, **kw):
    """KIND는 너무 빨리 부르면 429를 주므로 0.6초 간격을 두고, 429면 길게 쉬었다 재시도."""
    for i in range(6):
        if "krx.co.kr" in url:
            wait = 0.6 - (time.time() - _last[0])
            if wait > 0: time.sleep(wait)
            _last[0] = time.time()
        try:
            r = S.request(method, url, timeout=30, **kw)
            if r.status_code == 429:
                time.sleep(15 * (i + 1)); continue
            r.raise_for_status()
            return r
        except requests.HTTPError:
            raise
        except Exception:
            if i == 5: raise
            time.sleep(3 * (i + 1))
    r.raise_for_status()
    return r


def _get(url, **kw):
    return _req("GET", url, **kw)


def _post(url, data):
    return _req("POST", url, data=data)


def market_alerts(menu, start, end):
    """시장경보 목록. menu 1=투자주의, 2=투자경고, 3=투자위험.
    반환: dict 목록 (name, market, isur, cols)"""
    fwd = {1: "invstcautnisu_sub", 2: "invstwarnisu_sub", 3: "invstriskisu_sub"}[menu]
    r = _post(f"{KIND}/investwarn/investattentwarnrisky.do", {
        "method": "investattentwarnriskySub", "currentPageSize": "3000", "pageIndex": "1",
        "menuIndex": str(menu), "forward": fwd, "marketType": "", "orderMode": "", "orderStat": "",
        "startDate": start, "endDate": end})
    s = BeautifulSoup(r.text, "lxml")
    out = []
    for tr in s.select("tbody tr"):
        tds = tr.select("td")
        if len(tds) < 4:
            continue
        img = tds[1].select_one("img")
        a = tds[1].select_one("a")
        m = re.search(r"companysummary_open\('([^']+)'", a.get("onclick", "")) if a else None
        out.append({
            "name": tds[1].get_text(strip=True),
            "market": {"코스닥": "코스닥", "유가증권": "코스피"}.get(img.get("alt") if img else "", img.get("alt") if img else ""),
            "isur": m.group(1) if m else "",
            "cols": [td.get_text(" ", strip=True) for td in tds[2:]],
        })
    return out


def day_disclosures(date):
    """하루치 전체 공시 목록 (시장감시위원회 공시만)."""
    f = CACHE / f"day_{date}.json"
    import datetime as _dt
    today = _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=9))).date().isoformat()
    if f.exists() and date < today:
        return json.loads(f.read_text(encoding="utf-8"))
    r = _post(f"{KIND}/disclosure/todaydisclosure.do", {
        "method": "searchTodayDisclosureSub", "currentPageSize": "3000", "pageIndex": "1",
        "orderMode": "0", "orderStat": "D", "forward": "todaydisclosure_sub", "chose": "S",
        "todayFlag": "N", "selDate": date})
    s = BeautifulSoup(r.text, "lxml")
    out = []
    for tr in s.select("tbody tr"):
        t = tr.get_text(" ", strip=True)
        if "시장감시위원회" not in t:
            continue
        tds = tr.select("td")
        oc = " ".join(a.get("onclick", "") for a in tr.select("a"))
        m = re.search(r"openDisclsViewer\('(\d+)'", oc)
        if not m or len(tds) < 3:
            continue
        mi = re.search(r"companysummary_open\('([^']+)'", oc)
        out.append({"date": date, "isur": mi.group(1) if mi else "", "time": tds[0].get_text(strip=True), "name": tds[1].get_text(strip=True),
                    "title": tds[2].get_text(" ", strip=True), "acptno": m.group(1)})
    if date < today:  # 당일 목록은 저녁에 늘어나므로 저장하지 않음
        f.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def disclosure_text(acptno):
    """공시 본문을 평문으로."""
    f = CACHE / f"doc_{acptno}.txt"
    if f.exists():
        return f.read_text(encoding="utf-8")
    v = _get(f"{KIND}/common/disclsviewer.do", params={"method": "search", "acptno": acptno, "docno": "", "viewerhost": "", "viewerport": ""}).text
    m = re.search(r"<option value='(\d+)\|Y'", v) or re.search(r"<option value='(\d+)\|", v)
    if not m:
        raise RuntimeError(f"본문 문서번호 없음 {acptno}")
    c = _get(f"{KIND}/common/disclsviewer.do", params={"method": "searchContents", "docNo": m.group(1)}).text
    p = re.search(r"setPath\('[^']*','([^']+\.htm)'", c)
    if not p:
        raise RuntimeError(f"본문 경로 없음 {acptno}")
    raw = _get(p.group(1)).content
    try:
        html = raw.decode("utf-8")
    except UnicodeDecodeError:
        html = raw.decode("cp949", "replace")
    txt = BeautifulSoup(html, "lxml").get_text("\n", strip=True).replace("\xa0", " ")
    f.write_text(txt, encoding="utf-8")
    return txt


_codes = None


def stock_code(name, isur=""):
    """종목명 → (6자리 코드, 시장). 네이버 자동완성 사용, 캐시."""
    global _codes
    f = CACHE / "codes.json"
    if _codes is None:
        _codes = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    if name in _codes:
        return tuple(_codes[name])
    r = _get("https://ac.stock.naver.com/ac", params={"q": name, "target": "stock"}).json()
    hit = next((i for i in r.get("items", []) if i["name"] == name and i.get("nationCode") == "KOR"), None)
    if not hit and re.fullmatch(r"[0-9A-Z]{5}", isur or ""):
        # 네이버에 이름이 없으면 KIND 회사코드 + '0' (보통주)로 시세가 나오는지 확인
        if daily_closes(isur + "0", 3):
            hit = {"code": isur + "0", "typeCode": ""}
    if not hit:
        return (None, None)
    mk = {"KOSPI": "코스피", "KOSDAQ": "코스닥"}.get(hit.get("typeCode"), hit.get("typeName"))
    _codes[name] = [hit["code"], mk]
    f.write_text(json.dumps(_codes, ensure_ascii=False), encoding="utf-8")
    return hit["code"], mk


def daily_closes(symbol, count=300):
    """네이버 일별 종가 [(YYYY-MM-DD, close, volume)]. symbol은 종목코드 또는 KOSPI/KOSDAQ."""
    r = _get("https://fchart.stock.naver.com/sise.nhn",
             params={"symbol": symbol, "timeframe": "day", "count": count, "requestType": "0"})
    out = []
    for d in re.findall(r'data="([^"]+)"', r.text):
        p = d.split("|")
        if len(p) < 6 or p[4] in ("", "0"):
            continue
        out.append((f"{p[0][:4]}-{p[0][4:6]}-{p[0][6:]}", float(p[4]), int(float(p[5] or 0))))
    return out


def all_stocks():
    """코스피·코스닥 전 종목(우선주 포함, ETF 제외): [{code,name,market,cap}] (시총 억원)."""
    out = []
    for mk, mkname in (("KOSPI", "코스피"), ("KOSDAQ", "코스닥")):
        page = 1
        while True:
            r = _get(f"https://m.stock.naver.com/api/stocks/marketValue/{mk}",
                     params={"page": page, "pageSize": 100}).json()
            for s in r.get("stocks", []):
                if s.get("stockEndType") != "stock":
                    continue
                out.append({"code": s["itemCode"], "name": s["stockName"], "market": mkname,
                            "cap": int(s.get("marketValue", "0").replace(",", "") or 0)})
            if page * 100 >= r.get("totalCount", 0) or not r.get("stocks"):
                break
            page += 1
    return out
