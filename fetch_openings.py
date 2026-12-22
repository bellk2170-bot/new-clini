# 심평원 요양기관 개폐업정보조회 → 신규 개원 CSV (좌표 포함)
# GitHub Actions에서 주기적으로 실행됩니다.
# 필요한 Secrets: SERVICE_KEY (심평원), KAKAO_REST (카카오 REST API 키)

import os, sys, csv, subprocess, time, datetime, json, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
import xml.etree.ElementTree as ET

START = time.time()
sys.stdout.reconfigure(line_buffering=True)  # 진행 상황이 실행 기록에 바로 보이게

SERVICE_KEY = os.environ.get("SERVICE_KEY", "").strip()
KAKAO_REST  = os.environ.get("KAKAO_REST", "").strip()
if not SERVICE_KEY:
    raise SystemExit("SERVICE_KEY 없음. 깃헙 Settings > Secrets 에 등록하세요.")
if not KAKAO_REST:
    raise SystemExit("KAKAO_REST 없음. 깃헙 Settings > Secrets 에 등록하세요.")

# ── 전국 약국 목록 (지도 앱에서 거래처의 약국 이름을 찾는 용도) ─────────────
# 공공데이터포털에서 "건강보험심사평가원_약국정보서비스" 활용신청이 되어 있어야 합니다.
# 실패해도 아래 신규 개원 수집은 그대로 진행됩니다.
PHARM = "https://apis.data.go.kr/B551182/pharmacyInfoService/getParmacyBasisList"

def pharm_page(page, size):
    """한 쪽 조회. 심평원 서버 오류(코드 99 등)가 잦아 간격을 늘려 가며 재시도"""
    url = PHARM + "?" + urllib.parse.urlencode(
        {"serviceKey": SERVICE_KEY, "numOfRows": str(size), "pageNo": str(page)})
    for wait in (5, 15, 30, 0):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "gh-action"})
            with urllib.request.urlopen(req, timeout=60) as r:
                root = ET.fromstring(r.read())
            code = root.findtext(".//resultCode")
            if code == "00": return root
            err = f"API 응답 {code}: {root.findtext('.//resultMsg') or root.findtext('.//returnAuthMsg')}"
        except Exception as ex:
            err = str(ex)
        print(f"  약국 목록 {page}쪽 재시도: {err[:150]}")
        time.sleep(wait)
    raise RuntimeError(err)

def read_pharm(root, out):
    for it in root.findall(".//item"):
        name, addr = (it.findtext("yadmNm") or "").strip(), (it.findtext("addr") or "").strip()
        if name and addr: out[(name, addr)] = 1

def collect_pharmacies():
    """약국 목록 수집. 일부 쪽이 실패하면 건너뛰었다가 마지막에 한 번 더 시도하고, 받은 만큼 돌려준다"""
    size = 1000
    try:
        root = pharm_page(1, size)
    except RuntimeError:
        size = 200          # 한 번에 많이 요청해서 나는 오류일 수 있어 작게 다시 시도
        root = pharm_page(1, size)
    total = int(root.findtext(".//totalCount") or 0)
    out, todo = {}, list(range(2, -(-total // size) + 1))
    read_pharm(root, out)
    for _ in range(2):
        failed = []
        for page in todo:
            if len(failed) >= 5 or time.time() - START > 15 * 60: failed.append(page); continue
            try: read_pharm(pharm_page(page, size), out)
            except RuntimeError: failed.append(page)
        todo = failed
        if not todo: break
    print(f"약국 목록 {len(out)}곳 수집 (전체 {total}곳, 못 받은 쪽 {len(todo)}개)")
    if todo:   # 못 받은 쪽은 지난번 파일로 보충
        try:
            with open("pharmacies.csv", encoding="utf-8-sig") as f:
                for r in csv.DictReader(f): out[(r["name"], r["addr"])] = 1
        except FileNotFoundError: pass
    if len(out) < 10000: raise RuntimeError(f"{len(out)}곳만 수집됨 — 저장하지 않음")
    return out

def save_pharmacies():
    if not pharmacies: return
    with open("pharmacies.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f); w.writerow(["name", "addr"]); w.writerows(sorted(pharmacies))
    subprocess.run(["git", "add", "pharmacies.csv"], check=True)  # 커밋은 워크플로의 저장 단계에서 함께
    print(f"약국 목록 {len(pharmacies)}곳 저장")

pharmacies = None
try:
    pharmacies = collect_pharmacies()
except Exception as ex:
    print(f"::warning::약국 목록 갱신 실패: {ex}")

BASE = "https://apis.data.go.kr/B551182/yadmOpCloInfoService2/getHospPharmacyOpCloList1"
KAKAO_GEO = "https://dapi.kakao.com/v2/local/search/address.json"
# GitHub 서버에서 카카오로 직접 접속하면 막히는 일이 있어, 내 Vercel 사이트를 거쳐서 조회한다
KAKAO_RELAY = "https://new-clini.vercel.app/api/kakao"

# 심평원 자체 시도코드 (행정표준코드와 다름!)
SIDO_NM = {"110000":"서울","210000":"부산","220000":"인천","230000":"대구","240000":"광주","250000":"대전",
           "260000":"울산","310000":"경기","320000":"강원","330000":"충북","340000":"충남","350000":"전북",
           "360000":"전남","370000":"경북","380000":"경남","390000":"제주","410000":"세종"}
SIDO = list(SIDO_NM)

# 최근 12개월치만 수집 (1년 넘은 건 제외)
_t = datetime.date.today()
MONTHS, _y, _m = [], _t.year, _t.month
for _ in range(12):
    MONTHS.append(f"{_y}{_m:02d}")
    _m -= 1
    if _m == 0: _m = 12; _y -= 1

def fetch_hira(crtr, sido, page):
    params = {"serviceKey": SERVICE_KEY, "numOfRows": "1000", "pageNo": str(page),
              "crtrYm": crtr, "yadmTp": "0", "opCloTp": "1", "sidoCd": sido}
    req = urllib.request.Request(
        BASE + "?" + urllib.parse.urlencode(params),
        headers={"User-Agent": "gh-action"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return r.read()

def parse_hira(xml_bytes, out):
    root = ET.fromstring(xml_bytes)
    code = root.findtext(".//resultCode")
    if code not in (None, "00"):
        raise RuntimeError(f"API 오류 {code}: {root.findtext('.//resultMsg')}")
    total = int(root.findtext(".//totalCount") or 0)
    items = root.findall(".//item")
    for it in items:
        g = lambda t: (it.findtext(t) or "").strip()
        e = g("estbDd")
        date = f"{e[0:4]}-{e[4:6]}-{e[6:8]}" if len(e) == 8 else e
        out.append({"요양기관명": g("yadmNm"), "요양종별": g("clCdNm"),
                    "시도명": g("sidoCdNm"), "도로명주소": g("addr"),
                    "표시과목명": g("shwSbjtCdNm"), "개설일자": date,
                    "전화번호": g("telno"), "lat": "", "lng": ""})
    return total, len(items)

def clean_addr(addr):
    """카카오 지오코딩 성공률을 높이기 위한 주소 정제"""
    import re
    a = addr
    # 괄호 제거
    a = re.sub(r'\([^)]*\)', '', a)
    # 물결표 범위 → 첫 번째 호수만 (101~108호, 701호~740호)
    a = re.sub(r'(\d+)\s*호?\s*[~～]\s*\d+\s*호', r'\1호', a)
    # 알파벳 호수 (A204, A205, ... → 제거)
    a = re.sub(r',?\s*[A-Za-z]\d+(?:,\s*[A-Za-z]\d+)*', '', a)
    # 지하 + 역명 제거 (발산역(5호선) 같은 표기)
    a = re.sub(r'[가-힣]+역\([^)]*\)', '', a)
    # 쉼표 뒤 층/호/건물명 제거
    a = re.sub(r',.*$', '', a)
    # 도로명+건물번호까지만 추출
    m = re.match(r'^(.*?(?:대로|로)(?:\s*\d+(?:가|번)?길)?\s*(?:지하)?\s*\d+(?:-\d+)?)', a)
    if m: a = m.group(1)
    a = re.sub(r'\s+', ' ', a).strip()
    return a if a else addr

geo_errors = []   # 연속 통신 오류 (키 오류·한도 초과·장애 감지용)
GEO_STOP = 20

def ask_kakao(query, relay):
    if relay:
        url = KAKAO_RELAY + "?" + urllib.parse.urlencode({"type": "address", "query": query, "size": 1})
        head = {"x-relay-key": KAKAO_REST}
    else:
        url = KAKAO_GEO + "?" + urllib.parse.urlencode({"query": query, "size": 1})
        head = {"Authorization": f"KakaoAK {KAKAO_REST}"}
    req = urllib.request.Request(url, headers={**head, "User-Agent": "gh-action"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read()).get("documents", [])

def pick_route():
    """카카오에 닿는 길을 고른다: Vercel 경유 → 직접. 둘 다 안 되면 None"""
    for relay in (True, False):
        try:
            if ask_kakao("서울 중구 세종대로 110", relay): return relay
            err = "결과 없음"
        except Exception as e:
            err = str(e)
        print(f"  [좌표] {'Vercel 경유' if relay else '카카오 직접'} 접속 실패: {err}")
    return None

def geocode_kakao(addr):
    """카카오 주소 검색 API → (lat, lng) 또는 (None, None). 실패 시 정제 주소로 재시도."""
    for query in dict.fromkeys([addr, clean_addr(addr)]):
        if ROUTE is None or len(geo_errors) >= GEO_STOP: return None, None
        try:
            docs = ask_kakao(query, ROUTE)
            geo_errors.clear()
            if docs: return docs[0]["y"], docs[0]["x"]
        except Exception as e:
            geo_errors.append(str(e))
            if len(geo_errors) <= 3: print(f"  [좌표오류] {query[:30]}: {e}")
    return None, None

# ── 1단계: 개원 데이터 수집 ──────────────────────────────────
# 지난번 결과 (수집 실패분 유지 + 좌표 재사용)
try:
    with open("new-clinics.csv", encoding="utf-8-sig") as f:
        prev_rows = list(csv.DictReader(f))
except FileNotFoundError:
    prev_rows = []

def collect(job):
    """한 기준월·시도 수집. 3번 시도해도 실패하면 None"""
    crtr, sido = job
    # 심평원 서버가 계속 실패하거나 너무 오래 걸리면 나머지는 지난번 자료로 대신한다
    if fails[0] >= 12 or time.time() - START > 25 * 60: return None
    for attempt in range(3):
        try:
            out, page = [], 1
            while True:
                total, cnt = parse_hira(fetch_hira(crtr, sido, page), out)
                if cnt == 0 or len(out) >= total: fails[0] = 0; return out
                page += 1
        except Exception as ex:
            err = ex
            time.sleep(2 * (attempt + 1))
    fails[0] += 1
    print(f"[경고] {crtr}/{SIDO_NM[sido]} 수집 실패: {str(err)[:120]}")
    if fails[0] == 12: print("::warning::심평원 서버가 계속 응답하지 않아 나머지는 지난번 자료를 유지")
    return None

fails = [0]   # 연속 실패 횟수
jobs = [(c, s) for c in MONTHS for s in SIDO]
rows, kept = [], 0
with ThreadPoolExecutor(4) as ex:
    for n, (job, got) in enumerate(zip(jobs, ex.map(collect, jobs)), 1):
        ym = f"{job[0][:4]}-{job[0][4:]}"
        old = [r for r in prev_rows if r["개설일자"].startswith(ym) and r["시도명"].startswith(SIDO_NM[job[1]])]
        if got is None or (not got and len(old) >= 3):   # 실패했거나 갑자기 0건 → 지난번 자료 유지
            got = [dict(r) for r in old]; kept += len(got)
        rows += got
        if n % len(SIDO) == 0: print(f"기준월 {job[0]} 완료 — 누적 {len(rows)}건")
if kept: print(f"수집이 안 된 구간은 지난번 자료 {kept}건 유지")

# 중복 제거
seen, uniq = set(), []
for r in rows:
    k = (r["요양기관명"], r["도로명주소"], r["개설일자"])
    if k not in seen: seen.add(k); uniq.append(r)
print(f"중복 제거 후: {len(uniq)}건")

# ── 2단계: 좌표 변환 (카카오) ────────────────────────────────
# 이전 실행에서 저장된 좌표 재사용 (좌표 없는 기관만 변환)
prev_coords = {r["도로명주소"]: (r["lat"], r["lng"]) for r in prev_rows if r.get("lat") and r.get("lng")}
for r in uniq:
    if r["도로명주소"] in prev_coords: r["lat"], r["lng"] = prev_coords[r["도로명주소"]]
need = list(dict.fromkeys(r["도로명주소"] for r in uniq if r["도로명주소"] and not r["lat"]))
print(f"좌표: 재사용 {len(uniq) - sum(1 for r in uniq if not r['lat'])}건 / 변환할 주소 {len(need)}건")
ROUTE = pick_route() if need else None
with ThreadPoolExecutor(6) as ex:
    found = dict(zip(need, ex.map(geocode_kakao, need)))
for r in uniq:
    lat, lng = found.get(r["도로명주소"], (None, None))
    if lat: r["lat"], r["lng"] = lat, lng
if need and ROUTE is None:
    print("::warning::카카오에 접속하지 못해 좌표 변환을 건너뜀 (앱이 대신 변환함)")
elif len(geo_errors) >= GEO_STOP:
    print(f"::warning::좌표 변환 중단: {geo_errors[-1]}")
print(f"좌표: 신규변환 {sum(1 for v in found.values() if v[0])}건 / 실패 {sum(1 for v in found.values() if not v[0])}건")

# ── 3단계: CSV 저장 ──────────────────────────────────
# 실행하는 동안 저장소에 올라온 파일이 있으면 먼저 받아온다 (마지막 push --force로 지워지지 않게)
g = subprocess.run(["git", "pull", "--ff-only"], capture_output=True, text=True)
print("저장소 최신 상태 확인:", (g.stdout or g.stderr).strip().splitlines()[-1:] )
save_pharmacies()

# 안전장치: 수집이 비정상적으로 적으면(0건 등) 기존 파일을 덮어쓰지 않음
if len(uniq) < 50:   # 정상이면 보통 수백~2000건대
    print(f"⚠ 수집 {len(uniq)}건 — 비정상으로 적어 저장 중단(기존 파일 보존)")
    raise SystemExit(0)

cols = ["요양기관명","요양종별","시도명","도로명주소","표시과목명","개설일자","전화번호","lat","lng"]
with open("new-clinics.csv", "w", encoding="utf-8-sig", newline="") as f:
    w = csv.DictWriter(f, fieldnames=cols)
    w.writeheader()
    for r in uniq: w.writerow(r)

print(f"완료: {len(uniq)}건 저장 (최근 12개월, 좌표 포함)")
