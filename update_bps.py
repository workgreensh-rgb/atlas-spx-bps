"""ATLAS S&P500 BPS 주간 갱신기 (SEC EDGAR XBRL frames, 표준 라이브러리만 사용)

BPS(t) = BPS(t-1) x [양 분기 모두 같은 항목으로 보고한 편입 기업의 자본 합계(t) / 합계(t-1)]
검사를 통과하지 못하면 data/spx_bps.json의 기존 값을 그대로 두고 status에 사유를 남긴다.
모든 값은 추정치이며 S&P 공식 BPS가 아니다.
"""
import datetime as dt, gzip, json, os, pathlib, re, sys, time, urllib.error, urllib.request
from html.parser import HTMLParser

OUT = pathlib.Path(__file__).parent / "data" / "spx_bps.json"
TAGS = ["StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]
WIKI = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
FRAME = "https://data.sec.gov/api/xbrl/frames/us-gaap/{}/USD/CY{}Q{}I.json"
MIN_MEMBERS, MAX_MEMBERS = 480, 510   # CIK 기준(복수 종류주 제거 후)
MIN_COUNT_COV = 0.90                  # 비교 기업 수 / 대상 기업 수
GROWTH_RANGE = (-0.05, 0.08)          # 분기 자본 성장률 허용 범위
MAX_REVISION = 0.01                   # 확정 분기 재계산 시 자동 반영 허용 폭


class Hold(Exception):
    """검사 미통과: 기존 값 유지"""


def get(url):
    ua = os.environ["SEC_USER_AGENT"]          # 요청자 식별용: 저장소 주소 또는 연락처
    for i in range(4):
        try:
            time.sleep(0.5)                    # SEC 한도(초당 10회)보다 낮게
            r = urllib.request.urlopen(urllib.request.Request(
                url, headers={"User-Agent": ua, "Accept-Encoding": "gzip"}), timeout=60)
            b = r.read()
            return gzip.decompress(b) if r.headers.get("Content-Encoding") == "gzip" else b
        except Exception as e:
            if isinstance(e, urllib.error.HTTPError) and i == 3:
                b = e.read()
                if e.headers.get("Content-Encoding") == "gzip": b = gzip.decompress(b)
                t = re.sub(r"<(style|script).*?</\1>|<[^>]+>", " ", b.decode("utf-8", "replace"), flags=re.S)
                print("응답 설명:", re.sub(r"\s+", " ", re.sub(r"\d+\.\d+\.\d+\.\d+", "x.x.x.x", t))[:500])
            if i == 3:
                raise Hold(f"수집 실패 {url}: {e}")
            time.sleep(5 * 2 ** i)


class Table(HTMLParser):
    """id=constituents 표의 행을 텍스트로 추출"""
    def __init__(self):
        super().__init__(); self.on = False; self.rows = []; self.cell = None
    def handle_starttag(self, t, a):
        if t == "table" and dict(a).get("id") == "constituents": self.on = True
        elif self.on and t == "tr": self.rows.append([])
        elif self.on and t in ("td", "th") and self.rows: self.cell = ""
    def handle_endtag(self, t):
        if self.on and t in ("td", "th") and self.cell is not None:
            self.rows[-1].append(self.cell.strip()); self.cell = None
        elif t == "table": self.on = False
    def handle_data(self, d):
        if self.cell is not None: self.cell += d


def members(html):
    p = Table(); p.feed(html)
    if not p.rows: raise Hold("구성종목 표 없음")
    h = p.rows[0]
    try: ic, ia = h.index("CIK"), h.index("Date added")
    except ValueError: raise Hold(f"구성종목 표 형식 변경: {h}")
    out = {}
    for r in p.rows[1:]:
        if len(r) <= max(ic, ia) or not r[ic].isdigit(): continue
        try: added = dt.date.fromisoformat(r[ia][:10])
        except ValueError: added = dt.date(1957, 3, 4)
        c = int(r[ic]); out[c] = min(added, out.get(c, added))
    if not MIN_MEMBERS <= len(out) <= MAX_MEMBERS:
        raise Hold(f"구성종목 수 이상: {len(out)}")
    return out


def qend(y, q): return dt.date(y + (q == 4), q * 3 % 12 + 1, 1) - dt.timedelta(1)
def nextq(y, q): return (y + 1, 1) if q == 4 else (y, q + 1)
def prevq(y, q): return (y - 1, 4) if q == 1 else (y, q - 1)
def parse(d): d = dt.date.fromisoformat(d); return d.year, d.month // 3


def growth(mem, cur, prv, prev_end):
    """cur/prv: 항목별 {cik: 값}. 같은 항목이 양쪽에 있는 기업만 비교."""
    elig = [c for c, a in mem.items() if a <= prev_end]
    pairs = {}
    for c in elig:
        for t in TAGS:
            if c in cur[t] and c in prv[t]:
                pairs[c] = (cur[t][c], prv[t][c]); break
    if not elig or not pairs: raise Hold("비교 가능한 기업 없음")
    base = sum(p for _, p in pairs.values())
    g = sum(n for n, _ in pairs.values()) / base - 1
    top = sorted(((round((n - p) / base * 100, 2), c) for c, (n, p) in pairs.items()),
                 key=lambda x: -abs(x[0]))[:5]
    return g, len(pairs), len(elig), top


def check(g, n, e):
    if n / e < MIN_COUNT_COV: raise Hold(f"보고 기업 부족 {n}/{e}")
    if not GROWTH_RANGE[0] <= g <= GROWTH_RANGE[1]: raise Hold(f"자본 성장률 이상 {g:+.2%}")


def run(state, today, mem, frame):
    """state를 갱신한 새 dict를 반환. frame(tag, y, q) -> {cik: 값}"""
    s = json.loads(json.dumps(state)); notes = []
    def calc(y, q):
        py, pq = prevq(y, q)
        cur = {t: frame(t, y, q) for t in TAGS}; prv = {t: frame(t, py, pq) for t in TAGS}
        r = growth(mem, cur, prv, qend(py, pq)); check(*r[:3]); return r
    # 1) 최근 분기 재계산(늦은 제출·정정 반영)
    rows = s["bps"]; last = rows[-1]
    if len(rows) > 1:
        g, n, e, top = calc(*parse(last["q"]))
        new = round(rows[-2]["v"] * (1 + g), 2); rev = new / last["v"] - 1
        if abs(rev) <= MAX_REVISION:
            last.update(v=new, g=round(g, 5), n=n, e=e, top=top)
        else: notes.append(f"{last['q']} 재계산 차이 {rev:+.2%}: 자동 반영 보류, 확인 필요")
    # 2) 다음 분기(분기말 이후에만, 검사 통과 시에만 추가)
    y, q = nextq(*parse(last["q"]))
    if today > qend(y, q):
        try:
            g, n, e, top = calc(y, q)
            rows.append({"q": str(qend(y, q)), "v": round(last["v"] * (1 + g), 2),
                         "g": round(g, 5), "n": n, "e": e, "top": top,
                         "eff": str(today)})    # eff 이전 날짜에는 적용 금지(미래 정보 소급 방지)
        except Hold as h: notes.append(f"{qend(y, q)} 대기: {h}")
    s.update(status="확인 필요" if any("확인 필요" in x for x in notes) else "정상",
             notes=notes, checked=str(today), ok=str(today))
    return s


def main():
    state = json.loads(OUT.read_text("utf-8")); today = dt.datetime.now(dt.timezone.utc).date()
    cache = {}
    def frame(t, y, q):
        if (t, y, q) not in cache:
            try: d = json.loads(get(FRAME.format(t, y, q)))["data"]
            except (ValueError, KeyError) as e: raise Hold(f"SEC 응답 형식 이상: {e}")
            cache[t, y, q] = {r["cik"]: r["val"] for r in d}
        return cache[t, y, q]
    try: new = run(state, today, members(get(WIKI).decode("utf-8")), frame); rc = 0
    except Hold as h:
        new = dict(state, status="실패: 기존 값 유지", notes=[str(h)], checked=str(today)); rc = 1
    tmp = OUT.with_suffix(".tmp"); tmp.write_text(json.dumps(new, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(OUT); print(new["status"], new["notes"], new["bps"][-1]); return rc


if __name__ == "__main__": sys.exit(main())
