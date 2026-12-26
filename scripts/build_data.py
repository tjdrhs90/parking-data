#!/usr/bin/env python3
"""공영·무료 주차장 지도 데이터 갱신 스크립트.

수집 → 정규화 → 정정값 적용 → 검증 → (바뀌었으면) v1/*.json 출력 → status.json.

  python scripts/build_data.py                       # 공공데이터포털 API (DATA_GO_KR_KEY 필요)
  python scripts/build_data.py --from-csv FILE.csv   # 표준데이터 CSV(cp949)로 주차장만, 충전소는 기존 파일 유지
                               [--ev-xml FILE.xml]   # 충전소 응답 XML 을 파일로 넣기(테스트·수동)

규칙
- 인증키는 환경변수 DATA_GO_KR_KEY 로만 받는다. 요청 URL·키를 로그에 찍지 않는다.
- 검증에 하나라도 걸리면 데이터 파일을 건드리지 않고 status.json 만 쓰고 exit 1.
- 원천 필드명 오타(weekdayOperColseHhmm, holidayCloseOpenHhmm)는 고치지 않고 그대로 읽는다.
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import gzip
import hashlib
import json
import math
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import schema  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
KST = dt.timezone(dt.timedelta(hours=9))

PARKING_URL = "https://api.data.go.kr/openapi/tn_pubr_prkplce_info_api"
EV_INFO_URL = "https://apis.data.go.kr/B552584/EvCharger/getChargerInfo"

MIN_PARKING = 15000
DROP_RATIO = 0.9

# 표준데이터 CSV 열 이름 → API 응답 필드 이름. CSV 경로도 API 경로와 같은 정규화를 탄다.
CSV_TO_API = {
    "주차장관리번호": "prkplceNo",
    "주차장명": "prkplceNm",
    "주차장구분": "prkplceSe",
    "주차장유형": "prkplceType",
    "소재지도로명주소": "rdnmadr",
    "소재지지번주소": "lnmadr",
    "주차구획수": "prkcmprt",
    "급지구분": "feedingSe",
    "부제시행구분": "enforceSe",
    "운영요일": "operDay",
    "평일운영시작시각": "weekdayOperOpenHhmm",
    "평일운영종료시각": "weekdayOperColseHhmm",  # 원천 오타 그대로
    "토요일운영시작시각": "satOperOperOpenHhmm",
    "토요일운영종료시각": "satOperCloseHhmm",
    "공휴일운영시작시각": "holidayOperOpenHhmm",
    "공휴일운영종료시각": "holidayCloseOpenHhmm",  # 원천 오타 그대로
    "요금정보": "parkingchrgeInfo",
    "주차기본시간": "basicTime",
    "주차기본요금": "basicCharge",
    "추가단위시간": "addUnitTime",
    "추가단위요금": "addUnitCharge",
    "1일주차권요금적용시간": "dayCmmtktAdjTime",
    "1일주차권요금": "dayCmmtkt",
    "월정기권요금": "monthCmmtkt",
    "결제방법": "metpay",
    "특기사항": "spcmnt",
    "관리기관명": "institutionNm",
    "전화번호": "phoneNumber",
    "위도": "latitude",
    "경도": "longitude",
    "장애인전용주차구역보유여부": "pwdbsPpkZoneYn",
    "데이터기준일자": "referenceDate",
    "제공기관코드": "insttCode",
    "제공기관명": "insttNm",
}


class FetchError(RuntimeError):
    """수집 실패. 메시지에 URL·키를 넣지 않는다."""


class ValidationError(RuntimeError):
    pass


# ───────────────────────── 수집 ─────────────────────────

def _get(url: str, params: dict, timeout: int = 60, retries: int = 3) -> bytes:
    """GET. 실패해도 URL·쿼리(키 포함)를 예외·로그에 넣지 않는다."""
    full = url + "?" + urllib.parse.urlencode(params)
    last = ""
    for attempt in range(retries):
        try:
            req = urllib.request.Request(full, headers={"User-Agent": "parking-data-bot"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
        except urllib.error.URLError as e:
            last = f"연결 실패({type(e.reason).__name__})"
        except TimeoutError:
            last = "시간 초과"
        except OSError as e:
            last = f"OS 오류({type(e).__name__})"
        if attempt < retries - 1:
            time.sleep(2 * (attempt + 1))
    raise FetchError(f"요청 {retries}회 실패: {last}")


def _service_error(body: bytes) -> str | None:
    """포털 게이트웨이 오류(XML: SERVICE_KEY_IS_NOT_REGISTERED_ERROR 등)면 사유 코드."""
    m = re.search(rb"<returnReasonCode>(\d+)</returnReasonCode>", body)
    a = re.search(rb"<returnAuthMsg>([^<]*)</returnAuthMsg>", body)
    if m or a:
        return f"{(m.group(1) if m else b'').decode()} {(a.group(1) if a else b'').decode()}".strip()
    return None


def parse_parking_page(body: bytes) -> tuple[list[dict], int]:
    """표준데이터 API JSON 한 페이지 → (items, totalCount)."""
    err = _service_error(body)
    if err:
        raise FetchError(f"포털 오류: {err}")
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise FetchError("주차장 응답이 JSON 이 아님")
    resp = data.get("response", data)
    header = resp.get("header", {})
    code = str(header.get("resultCode", ""))
    if code == "03":  # 데이터 없음
        return [], 0
    if code != "00":
        raise FetchError(f"주차장 resultCode={code} {header.get('resultMsg', '')}")
    body_ = resp.get("body", {})
    items = body_.get("items") or []
    if isinstance(items, dict):
        items = items.get("item") or []
    if isinstance(items, dict):
        items = [items]
    return list(items), int(body_.get("totalCount") or 0)


def fetch_parking(key: str, rows_per_page: int = 1000) -> list[dict]:
    out: list[dict] = []
    page, total = 1, None
    while True:
        body = _get(PARKING_URL, {"serviceKey": key, "pageNo": page,
                                  "numOfRows": rows_per_page, "type": "json"})
        items, t = parse_parking_page(body)
        total = t if total is None else total
        out.extend(items)
        print(f"  주차장 {page}쪽 {len(items)}건 (누적 {len(out)}/{total})")
        if not items or len(out) >= total:
            break
        page += 1
        if page > 100:
            raise FetchError("주차장 페이지가 100쪽을 넘음")
    return out


def parse_ev_page(body: bytes) -> tuple[list[dict], int]:
    """환경공단 충전소 정보 XML 한 페이지 → (충전기 행, totalCount)."""
    err = _service_error(body)
    if err:
        raise FetchError(f"포털 오류: {err}")
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise FetchError("충전소 응답이 XML 이 아님")
    code = (root.findtext(".//header/resultCode") or root.findtext(".//resultCode") or "").strip()
    if code not in ("00", "0"):
        msg = root.findtext(".//resultMsg") or ""
        raise FetchError(f"충전소 resultCode={code} {msg}")
    total = root.findtext(".//header/totalCount") or root.findtext(".//body/totalCount") \
        or root.findtext(".//totalCount") or "0"
    items = [{c.tag: (c.text or "").strip() for c in it} for it in root.iter("item")]
    return items, int(total)


def fetch_ev_info(key: str, rows_per_page: int = 9999) -> list[dict]:
    """전국 충전기 목록. zcode 없이 전국을 페이지로 넘긴다(시도 목록을 하드코딩하지 않으려고)."""
    out: list[dict] = []
    page, total = 1, None
    while True:
        body = _get(EV_INFO_URL, {"serviceKey": key, "pageNo": page,
                                  "numOfRows": rows_per_page}, timeout=120)
        items, t = parse_ev_page(body)
        total = t if total is None else total
        out.extend(items)
        print(f"  충전기 {page}쪽 {len(items)}건 (누적 {len(out)}/{total})")
        if not items or len(out) >= total:
            break
        page += 1
        if page > 200:  # 개발계정 1,000회/일 안에서 끝나야 한다
            raise FetchError("충전소 페이지가 200쪽을 넘음")
    return out


def read_parking_csv(path: Path) -> list[dict]:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp949"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise FetchError("CSV 인코딩을 알 수 없음")
    rows = list(csv.DictReader(text.splitlines()))
    return [{CSV_TO_API.get(k, k): v for k, v in r.items()} for r in rows]


# ───────────────────────── 정규화 ─────────────────────────

def _s(v) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()


def _int(v) -> int | None:
    s = _s(v).replace(",", "")
    if not s:
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def _float(v) -> float | None:
    try:
        return float(_s(v))
    except ValueError:
        return None


def _hhmm(v) -> str | None:
    """'09:00' · '0900' · '9:00' → '0900'. 해석 못 하면 None."""
    s = _s(v).replace(":", "")
    if not s.isdigit() or len(s) not in (3, 4):
        return None
    s = s.zfill(4)
    h, m = int(s[:2]), int(s[2:])
    if h > 24 or m > 59 or (h == 24 and m != 0):
        return None
    return s


def _days(v) -> int | None:
    parts = [p for p in re.split(r"[+,·\s]+", _s(v)) if p]
    if not parts:
        return None
    bits = 0
    for p in parts:
        if p not in schema.DAY_BITS:
            return None
        bits |= schema.DAY_BITS[p]
    return bits


def _in_korea(lat, lng) -> bool:
    return (lat is not None and lng is not None
            and schema.LAT_RANGE[0] < lat < schema.LAT_RANGE[1]
            and schema.LNG_RANGE[0] < lng < schema.LNG_RANGE[1])


def _short_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:6]


def normalize_parking(raw: list[dict]) -> list[list]:
    """API 응답 행 → parking.json rows. id 로 정렬.

    앱 ID = `주차장관리번호@제공기관코드`. 원천 관리번호가 기관 사이에 겹치고(2026-12 CSV 1,039개),
    같은 기관 안에서도 겹치는 것(236건)이 있어, 그래도 겹치면 이름 해시를 붙인다.
    이름·좌표까지 같은 완전 중복은 기준일이 최신인 한 행만 남긴다.
    """
    cand = []
    for r in raw:
        lat, lng = _float(r.get("latitude")), _float(r.get("longitude"))
        if not _in_korea(lat, lng):
            continue
        no = _s(r.get("prkplceNo"))
        name = _s(r.get("prkplceNm"))
        if not no or not name:
            continue
        inst = _s(r.get("insttCode") or r.get("instt_code"))
        base = f"{no}@{inst}" if inst else no
        cand.append((base, r, round(lat, 6), round(lng, 6), name))

    # 완전 중복(같은 base·이름·좌표) → 기준일 최신 하나
    best: dict[tuple, tuple] = {}
    for c in cand:
        k = (c[0], c[4], c[2], c[3])
        if k not in best or _s(c[1].get("referenceDate")) > _s(best[k][1].get("referenceDate")):
            best[k] = c
    groups: dict[str, list] = {}
    for c in best.values():
        groups.setdefault(c[0], []).append(c)

    rows = []
    for base, items in groups.items():
        for base_, r, lat, lng, name in items:
            if len(items) == 1:
                pid = base_
            else:
                pid = f"{base_}#{_short_hash(f'{name}|{lat:.6f}|{lng:.6f}')}"
            rows.append(_parking_row(pid, r, lat, lng, name))
    rows.sort(key=lambda x: x[0])
    return rows


def _parking_row(pid: str, r: dict, lat: float, lng: float, name: str) -> list:
    addr = _s(r.get("rdnmadr")) or _s(r.get("lnmadr"))
    row = {
        "id": pid,
        "name": name,
        "se": schema.SE.get(_s(r.get("prkplceSe"))),
        "type": schema.TYPE.get(_s(r.get("prkplceType"))),
        "lat": lat,
        "lng": lng,
        "addr": addr or None,
        "slots": _int(r.get("prkcmprt")),
        "days": _days(r.get("operDay")),
        "wdOpen": _hhmm(r.get("weekdayOperOpenHhmm")),
        "wdClose": _hhmm(r.get("weekdayOperColseHhmm")),
        "satOpen": _hhmm(r.get("satOperOperOpenHhmm")),
        "satClose": _hhmm(r.get("satOperCloseHhmm")),
        "holOpen": _hhmm(r.get("holidayOperOpenHhmm")),
        "holClose": _hhmm(r.get("holidayCloseOpenHhmm")),
        "fee": schema.FEE.get(_s(r.get("parkingchrgeInfo")), 0),
        "baseMin": _int(r.get("basicTime")),
        "baseFee": _int(r.get("basicCharge")),
        "addMin": _int(r.get("addUnitTime")),
        "addFee": _int(r.get("addUnitCharge")),
        "dayMin": _int(r.get("dayCmmtktAdjTime")),
        "dayFee": _int(r.get("dayCmmtkt")),
        "monthFee": _int(r.get("monthCmmtkt")),
        "pay": _s(r.get("metpay")) or None,
        "note": _s(r.get("spcmnt")) or None,
        "tel": _s(r.get("phoneNumber")) or None,
        "ref": _s(r.get("referenceDate")) or None,
    }
    return [row[c] for c in schema.PARKING_COLS]


def _ev_kw(r: dict) -> int | None:
    v = _int(r.get("output"))
    if v:
        return v
    m = re.search(r"(\d+)\s*kW", _s(r.get("powerType")), re.I)
    return int(m.group(1)) if m else None


def _yn(v) -> str | None:
    """'Y'·'y'·'N' → 'Y'·'N'. 그 밖(빈 칸·이상값)은 None — 모름과 N 을 섞지 않는다."""
    s = _s(v).upper()
    return s if s in ("Y", "N") else None


def normalize_ev(raw: list[dict]) -> list[list]:
    """충전기 행 → 충전소(statId) 단위 rows(schema.EV_ROW_COLS). statId 로 정렬.

    이용 제한(limitYn)은 충전기마다 올 수 있어, 한 대라도 Y 면 충전소를 Y 로 본다
    (일부만 막힌 곳도 일반 이용자가 헛걸음할 수 있어서). 사유는 처음 나온 값을 쓴다.
    """
    by: dict[str, dict] = {}
    for r in raw:
        if _s(r.get("delYn")).upper() == "Y":
            continue
        sid = _s(r.get("statId"))
        lat, lng = _float(r.get("lat")), _float(r.get("lng"))
        if not sid or not _in_korea(lat, lng):
            continue
        st = by.get(sid)
        if st is None:
            pf = _s(r.get("parkingFree")).upper()
            st = by[sid] = {
                "statId": sid,
                "name": _s(r.get("statNm")),
                "lat": round(lat, 6),
                "lng": round(lng, 6),
                "addr": _s(r.get("addr")) or None,
                "useTime": _s(r.get("useTime")) or None,
                "busiNm": _s(r.get("busiNm")) or None,
                "busiCall": _s(r.get("busiCall")) or None,
                "fast": 0,
                "slow": 0,
                "maxKw": None,
                "parkingFree": pf if pf in ("Y", "N") else None,
                "note": _s(r.get("note")) or None,
                "zcode": _int(r.get("zcode")),
                "limitYn": None,
                "limitDetail": None,
            }
        lim = _yn(r.get("limitYn"))
        if lim == "Y" or (lim == "N" and st["limitYn"] is None):
            st["limitYn"] = lim
        if not st["limitDetail"]:
            st["limitDetail"] = _s(r.get("limitDetail")) or None
        if _s(r.get("chgerType")).zfill(2) in schema.EV_SLOW_TYPES:
            st["slow"] += 1
        else:
            st["fast"] += 1
        kw = _ev_kw(r)
        if kw and (st["maxKw"] is None or kw > st["maxKw"]):
            st["maxKw"] = kw
    rows = [[st[c] for c in schema.EV_ROW_COLS] for st in by.values() if st["name"]]
    rows.sort(key=lambda x: x[0])
    return rows


# ───────────────────────── 정정값 ─────────────────────────

def apply_overrides(parking: list[list], ev: list[list], ov: dict) -> list[str]:
    """overrides.json 을 제자리에서 적용한다. 원천과 같아진 정정값 목록을 돌려준다."""
    stale: list[str] = []
    for kind, rows, cols in (("parking", parking, schema.PARKING_COLS), ("ev", ev, schema.EV_ROW_COLS)):
        idx = {r[0]: r for r in rows}
        for rid, patch in (ov.get(kind) or {}).items():
            row = idx.get(rid)
            if row is None:
                stale.append(f"{kind}:{rid} (원천에 없음)")
                continue
            fields = {k: v for k, v in patch.items() if not k.startswith("_")}
            if all(k in cols and row[cols.index(k)] == v for k, v in fields.items()):
                stale.append(f"{kind}:{rid} (원천과 같아짐)")
            for k, v in fields.items():
                if k in cols and k != cols[0]:
                    row[cols.index(k)] = v
        hide = set((ov.get("hide") or {}).get(kind) or [])
        if hide:
            rows[:] = [r for r in rows if r[0] not in hide]
    return stale


# ───────────────────────── 엉뚱한 좌표 ─────────────────────────

# 원천이 새 행정구역 이름과 옛 이름을 섞어 쓴다. 자치구 이름(중구·서구)은 도시마다 겹쳐 시도를 붙여야 한다.
_SIDO = {"광주광역시": "전남광주통합특별시", "전라남도": "전남광주통합특별시",
         "전라북도": "전북특별자치도", "강원도": "강원특별자치도", "제주도": "제주특별자치도"}
MISPLACED_KM = 10        # 그 시군구 한가운데에서 이만큼 넘게 떨어졌고
MISPLACED_NEAR = 100     # 둘레 약 15km 칸에 시설이 이만큼 있는데
MISPLACED_OWN = 2        # 같은 시군구는 자기까지 이 수 이하이면 좌표가 틀린 것으로 본다


def region_of(addr) -> str | None:
    t = (addr or "").split()
    if len(t) < 2 or t[0][-1] not in "도시":
        return None
    if t[0] == "세종특별자치시":
        return t[0]
    if t[1][-1] in "시군":
        return t[1]
    if t[1][-1] == "구":
        return f"{_SIDO.get(t[0], t[0])} {t[1]}"
    return None


def drop_misplaced(parking: list[list], ev: list[list]) -> list[str]:
    """주소와 좌표가 서로 다른 지역을 가리키는 곳을 제자리에서 뺀다. 뺀 id 를 돌려준다.

    포천 아파트의 충전소가 나주에, 여러 곳이 서울시청 한 점에 찍혀 온다. 지도에서 그것을 믿고 가면 헛걸음한다.
    거리만 보면 섬·넓은 군(백령도·성산읍)이 걸리므로, 이웃 시설에 같은 시군구가 거의 없을 때만 뺀다.
    이웃이 적은 외딴 곳은 판단하지 않고 둔다. 손으로 고친 좌표가 이기도록 정정값 다음에 부른다.
    """
    pc, ec = schema.PARKING_COLS, schema.EV_ROW_COLS
    sets = [(rows, cols.index("lat"), cols.index("lng"), cols.index("addr"))
            for rows, cols in ((parking, pc), (ev, ec))]
    grid: dict[tuple, collections.Counter] = collections.defaultdict(collections.Counter)
    region: dict[str, list] = collections.defaultdict(list)
    for rows, la, ln, ad in sets:
        for r in rows:
            k = region_of(r[ad])
            if k:
                grid[int(r[la] * 20), int(r[ln] * 20)][k] += 1
                region[k].append((r[la], r[ln]))
    center = {k: (statistics.median(p[0] for p in v), statistics.median(p[1] for p in v))
              for k, v in region.items() if len(v) >= 8}
    dropped: list[str] = []
    for rows, la, ln, ad in sets:
        keep = []
        for r in rows:
            k = region_of(r[ad])
            if k in center:
                clat, clng = center[k]
                km = 111.2 * math.hypot(r[la] - clat, (r[ln] - clng) * math.cos(math.radians(clat)))
                if km > MISPLACED_KM:
                    a, b = int(r[la] * 20), int(r[ln] * 20)
                    cells = [grid[c] for c in ((a + x, b + y) for x in (-1, 0, 1) for y in (-1, 0, 1)) if c in grid]
                    if sum(c[k] for c in cells) <= MISPLACED_OWN \
                            and sum(sum(c.values()) for c in cells) >= MISPLACED_NEAR:
                        dropped.append(r[0])
                        continue
            keep.append(r)
        rows[:] = keep
    return dropped


# ───────────────────────── 검증 ─────────────────────────

def validate(parking: list[list], ev: list[list], prev: dict, *,
             min_parking: int = MIN_PARKING, require_ev: bool = False) -> list[str]:
    errs: list[str] = []
    n, m = len(parking), len(ev)
    if n < min_parking:
        errs.append(f"주차장 {n}건 < 최소 {min_parking}")
    if prev.get("parking") and n < prev["parking"] * DROP_RATIO:
        errs.append(f"주차장 {n}건이 이전 {prev['parking']}건의 90% 미만")
    if prev.get("ev") and m < prev["ev"] * DROP_RATIO:
        errs.append(f"충전소 {m}건이 이전 {prev['ev']}건의 90% 미만")
    if require_ev and m == 0:
        errs.append("충전소 0건")
    for kind, rows, need in (("주차장", parking, (0, 1, 4, 5)), ("충전소", ev, (0, 1, 2, 3))):
        ids = [r[0] for r in rows]
        dup = len(ids) - len(set(ids))
        if dup:
            errs.append(f"{kind} id 중복 {dup}건")
        miss = sum(1 for r in rows if any(r[i] in (None, "") for i in need))
        if miss:
            errs.append(f"{kind} 필수 필드 누락 {miss}건")
    # 정정값(overrides.json)에 손으로 넣은 오타가 그대로 나가지 않게
    li = schema.EV_ROW_COLS.index("limitYn")
    bad = sum(1 for r in ev if len(r) > li and r[li] not in ("Y", "N", None))
    if bad:
        errs.append(f"충전소 limitYn 값 이상 {bad}건")
    return errs


# ───────────────────────── 출력 ─────────────────────────

def dump(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def next_version(prev: int | None, today: dt.date) -> int:
    """YYYYMMDD00. 같은 날 다시 만들면 끝 두 자리를 올린다(정수 비교만으로 순서가 맞게)."""
    base = int(today.strftime("%Y%m%d")) * 100
    if prev is not None and prev >= base:
        return prev + 1
    return base


def load_prev(out_dir: Path) -> dict:
    vf = out_dir / "version.json"
    if not vf.exists():
        return {}
    v = json.loads(vf.read_text("utf-8"))
    return {"version": v.get("version"), "parking": v.get("parking", {}).get("count", 0),
            "ev": v.get("ev", {}).get("count", 0)}


def split_ev(ev: list[list]) -> tuple[list[list], list[list]]:
    """충전소 행(EV_ROW_COLS) → (ev.json rows, ev_limit.json rows).

    ev_limit 에는 제한(Y)이거나 사유가 있는 충전소만 넣는다. 앱은 N·없음을 똑같이 다루고
    (문구로 추정), 10만 곳을 다 넣으면 파일만 커진다.
    """
    n = len(schema.EV_COLS)
    base = [r[:n] for r in ev]
    lim = [[r[0], *r[n:n + len(schema.EV_LIMIT_FIELDS)]] for r in ev
           if len(r) > n and (r[n] == "Y" or r[n + 1])]
    return base, lim


def load_existing_ev(out_dir: Path) -> list[list]:
    """이미 낸 ev.json + ev_limit.json → EV_ROW_COLS 행(CSV 모드에서 충전소를 그대로 둘 때)."""
    ef, lf = out_dir / "ev.json", out_dir / "ev_limit.json"
    if not ef.exists():
        return []
    rows = json.loads(ef.read_text("utf-8"))["rows"]
    lim: dict[str, list] = {}
    if lf.exists():
        lim = {r[0]: r[1:] for r in json.loads(lf.read_text("utf-8"))["rows"]}
    blank = [None] * len(schema.EV_LIMIT_FIELDS)
    return [list(r) + list(lim.get(r[0], blank)) for r in rows]


def write_outputs(out_dir: Path, parking: list[list], ev: list[list], now: dt.datetime) -> dict:
    """바뀐 게 있으면 데이터·version 을 쓰고 결과를 돌려준다. 같으면 아무것도 안 쓴다."""
    out_dir.mkdir(parents=True, exist_ok=True)
    ev_base, ev_lim = split_ev(ev)
    pb = dump({"cols": schema.PARKING_COLS, "rows": parking})
    eb = dump({"cols": schema.EV_COLS, "rows": ev_base})
    lb = dump({"cols": schema.EV_LIMIT_COLS, "rows": ev_lim})
    pf, ef, vf = out_dir / "parking.json", out_dir / "ev.json", out_dir / "version.json"
    lf = out_dir / "ev_limit.json"
    same = pf.exists() and ef.exists() and vf.exists() and lf.exists() \
        and pf.read_bytes() == pb and ef.read_bytes() == eb and lf.read_bytes() == lb
    prev = load_prev(out_dir)
    if same:
        return {"changed": False, "version": prev.get("version")}
    refs = [r[-1] for r in parking if r[-1]]
    version = next_version(prev.get("version"), now.astimezone(KST).date())
    vb = dump({
        "schema": schema.SCHEMA,
        "version": version,
        "generatedAt": now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "parking": {"count": len(parking), "referenceDateMax": max(refs) if refs else None,
                    "sha256": sha256(pb), "bytes": len(pb)},
        "ev": {"count": len(ev_base), "sha256": sha256(eb), "bytes": len(eb)},
        # 옛 앱은 모르는 키라 무시한다. 새 앱은 이 sha256 으로 ev_limit.json 짝을 맞춘다.
        "evLimit": {"count": len(ev_lim), "sha256": sha256(lb), "bytes": len(lb)},
    })
    for path, b in ((pf, pb), (ef, eb), (lf, lb)):
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(b)
        tmp.replace(path)
    tmp = vf.with_suffix(".tmp")
    tmp.write_bytes(vb)
    tmp.replace(vf)  # version 은 마지막에 — 중간에 죽으면 앱은 옛 version 을 본다
    return {"changed": True, "version": version, "parkingBytes": len(pb), "evBytes": len(eb),
            "parkingGzip": len(gzip.compress(pb)), "evGzip": len(gzip.compress(eb))}


def write_status(root: Path, status: dict) -> None:
    (root / "status.json").write_text(
        json.dumps(status, ensure_ascii=False, indent=2) + "\n", "utf-8")


# ───────────────────────── main ─────────────────────────

def run(argv: list[str] | None = None, now: dt.datetime | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--from-csv", type=Path, help="표준데이터 CSV 로 주차장 데이터 만들기(API 안 부름)")
    ap.add_argument("--ev-xml", type=Path, action="append", default=[],
                    help="충전소 응답 XML 파일(여러 번 줄 수 있음). --from-csv 와 함께")
    ap.add_argument("--root", type=Path, default=ROOT, help="저장소 루트(테스트용)")
    ap.add_argument("--min-parking", type=int, default=MIN_PARKING)
    args = ap.parse_args(argv)

    now = now or dt.datetime.now(dt.timezone.utc)
    root: Path = args.root
    out_dir = root / "v1"
    prev = load_prev(out_dir)
    status = {"checkedAt": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "result": "failed",
              "source": "csv" if args.from_csv else "api"}

    try:
        if args.from_csv:
            print("주차장: CSV 읽기")
            raw_p = read_parking_csv(args.from_csv)
            if args.ev_xml:
                raw_e = []
                for f in args.ev_xml:
                    raw_e.extend(parse_ev_page(f.read_bytes())[0])
                ev = normalize_ev(raw_e)
            else:
                ev = load_existing_ev(out_dir)
            require_ev = False
        else:
            key = os.environ.get("DATA_GO_KR_KEY", "").strip()
            if not key:
                raise FetchError("DATA_GO_KR_KEY 가 없음")
            print("주차장: API 수집")
            raw_p = fetch_parking(key)
            print("충전소: API 수집")
            ev = normalize_ev(fetch_ev_info(key))
            require_ev = True
        parking = normalize_parking(raw_p)
        print(f"정규화: 원천 {len(raw_p)}행 → 주차장 {len(parking)}곳, 충전소 {len(ev)}곳")

        ovf = root / "overrides.json"
        ov = json.loads(ovf.read_text("utf-8")) if ovf.exists() else {}
        stale = apply_overrides(parking, ev, ov)
        for s in stale:
            print(f"  정리할 정정값: {s}")
        gone = drop_misplaced(parking, ev)
        if gone:
            print(f"  주소와 좌표가 다른 지역이라 뺀 곳: {len(gone)}")

        errs = validate(parking, ev, prev, min_parking=args.min_parking, require_ev=require_ev)
        if errs:
            raise ValidationError("; ".join(errs))

        res = write_outputs(out_dir, parking, ev, now)
        status.update(result="updated" if res["changed"] else "unchanged",
                      version=res["version"], parking=len(parking), ev=len(ev))
        if res["changed"]:
            print(f"갱신: version {res['version']} · parking.json {res['parkingBytes']:,}B "
                  f"(gzip {res['parkingGzip']:,}B) · ev.json {res['evBytes']:,}B (gzip {res['evGzip']:,}B)")
        else:
            print(f"변경 없음: version {res['version']} 유지")
        write_status(root, status)
        return 0
    except (FetchError, ValidationError) as e:
        status.update(message=str(e), version=prev.get("version"))
        write_status(root, status)
        print(f"실패: {e} — 데이터 파일은 그대로 둔다", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(run())
