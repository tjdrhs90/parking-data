import datetime as dt
import json
import shutil
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures"
sys.path.insert(0, str(HERE.parent / "scripts"))

import build_data as bd  # noqa: E402
import schema  # noqa: E402

NOW = dt.datetime(2026, 12, 5, 0, 12, tzinfo=dt.timezone.utc)
FAKE_KEY = "FAKEKEY+/==테스트키"


def col(row, name, cols=schema.PARKING_COLS):
    return row[cols.index(name)]


def parking_items():
    return bd.parse_parking_page((FIX / "parking_page.json").read_bytes())[0]


def ev_items():
    return bd.parse_ev_page((FIX / "ev_page.xml").read_bytes())[0]


# ───────── 정규화 ─────────

def test_parking_codes_and_times():
    rows = {col(r, "name"): r for r in bd.normalize_parking(parking_items())}
    r = rows["화곡8-2"]
    assert col(r, "id") == "115-2-000017@3150000"
    assert col(r, "se") == 1 and col(r, "type") == 2
    assert col(r, "days") == 7
    assert (col(r, "wdOpen"), col(r, "wdClose")) == ("0000", "2359")
    assert (col(r, "holOpen"), col(r, "holClose")) == ("0000", "0000")
    assert col(r, "fee") == 2
    assert (col(r, "baseMin"), col(r, "baseFee"), col(r, "addMin"), col(r, "addFee")) == (5, 50, 5, 50)
    assert col(r, "dayFee") is None and col(r, "monthFee") == 50000
    assert col(r, "ref") == "2026-10-26"


def test_null_vs_zero_and_address_fallback():
    rows = {col(r, "name"): r for r in bd.normalize_parking(parking_items())}
    r = rows["신방화역"]
    assert col(r, "fee") == 1
    assert col(r, "baseFee") == 0          # "0" 은 0
    assert col(r, "addMin") is None        # 빈 칸은 null
    assert col(r, "addr") == "서울특별시 강서구 방화동 1"  # 도로명 없으면 지번
    assert col(r, "days") == 3
    assert col(r, "tel") is None


def test_mixed_fee_thousands_and_2400():
    rows = {col(r, "name"): r for r in bd.normalize_parking(parking_items())}
    r = rows["덕정역 공영주차장"]
    assert col(r, "fee") == 3
    assert col(r, "baseFee") == 1000
    assert col(r, "wdClose") == "2400"
    assert rows["덕계공원 공영주차장"][schema.PARKING_COLS.index("fee")] == 3  # 유료+무료


def test_coordinate_filter_and_bad_codes():
    names = {col(r, "name") for r in bd.normalize_parking(parking_items())}
    assert "좌표없음" not in names and "해외좌표" not in names
    r = {col(r, "name"): r for r in bd.normalize_parking(parking_items())}["요일이상"]
    assert col(r, "days") is None
    assert col(r, "wdOpen") is None
    assert col(r, "fee") == 0


def test_duplicate_source_ids_become_unique():
    rows = bd.normalize_parking(parking_items())
    ids = [r[0] for r in rows]
    assert len(ids) == len(set(ids))
    duk = [r for r in rows if r[0].startswith("235-2-000039@5590000")]
    # 이름이 다른 두 곳은 해시가 붙고, 이름·좌표가 같은 완전 중복은 기준일 최신 하나만 남는다
    assert len(duk) == 2 and all("#" in r[0] for r in duk)
    gyeong = [r for r in duk if col(r, "name") == "덕계공원 공영주차장"][0]
    assert col(gyeong, "ref") == "2026-10-01" and col(gyeong, "slots") == 41
    # 같은 관리번호라도 기관이 다르면 해시 없이 구분된다
    assert "115-2-000017@B551000" in ids


def test_ids_are_stable_across_runs():
    a = [r[0] for r in bd.normalize_parking(parking_items())]
    b = [r[0] for r in bd.normalize_parking(list(reversed(parking_items())))]
    assert a == b


def test_ev_grouping():
    rows = {r[0]: r for r in bd.normalize_ev(ev_items())}
    c = lambda r, n: r[schema.EV_ROW_COLS.index(n)]  # noqa: E731
    assert set(rows) == {"TEST0001", "TEST0002", "TEST0005"}  # 삭제·좌표 오류 제외
    a = rows["TEST0001"]
    assert (c(a, "fast"), c(a, "slow"), c(a, "maxKw")) == (2, 1, 100)
    assert c(a, "parkingFree") == "Y" and c(a, "zcode") == 28
    b = rows["TEST0002"]
    assert (c(b, "fast"), c(b, "slow"), c(b, "maxKw")) == (0, 1, 7)  # output 없으면 powerType 에서
    assert c(b, "parkingFree") is None
    assert c(b, "busiCall") is None


def test_ev_limit_normalized():
    rows = {r[0]: r for r in bd.normalize_ev(ev_items())}
    c = lambda r, n: r[schema.EV_ROW_COLS.index(n)]  # noqa: E731
    # N·필드 없음·이상값(X) 이 섞이면 N — 이상값을 Y 로 올리지 않는다
    assert (c(rows["TEST0001"], "limitYn"), c(rows["TEST0001"], "limitDetail")) == ("N", None)
    # 소문자 y 도 Y
    assert c(rows["TEST0002"], "limitYn") == "Y"
    assert c(rows["TEST0002"], "limitDetail") == "입주민 외 이용 제한"
    # 한 대라도 Y 면 충전소는 Y, 사유는 빈 칸이 아닌 첫 값
    assert (c(rows["TEST0005"], "limitYn"), c(rows["TEST0005"], "limitDetail")) == ("Y", "직원 전용")
    assert bd._yn("") is None and bd._yn(None) is None and bd._yn(" n ") == "N"


def test_split_ev_keeps_ev_json_contract():
    base, lim = bd.split_ev(bd.normalize_ev(ev_items()))
    # ev.json 은 옛 앱이 읽는 14열 그대로
    assert all(len(r) == len(schema.EV_COLS) for r in base)
    # 제한(Y)이거나 사유가 있는 곳만 따로
    assert lim == [["TEST0002", "Y", "입주민 외 이용 제한"], ["TEST0005", "Y", "직원 전용"]]


def test_service_error_is_reported_without_url():
    with pytest.raises(bd.FetchError) as e:
        bd.parse_parking_page((FIX / "service_error.xml").read_bytes())
    assert "30" in str(e.value) and "http" not in str(e.value)


def test_result_code_not_00_fails():
    body = json.dumps({"response": {"header": {"resultCode": "22", "resultMsg": "LIMITED"}}}).encode()
    with pytest.raises(bd.FetchError):
        bd.parse_parking_page(body)


# ───────── 정정값 ─────────

def test_overrides_patch_hide_and_stale():
    p = bd.normalize_parking(parking_items())
    e = bd.normalize_ev(ev_items())
    ov = {
        "parking": {"115-2-000017@3150000": {"baseFee": 100, "_why": "test"},
                    "115-2-000017@B551000": {"fee": 1},
                    "없는ID": {"fee": 1}},
        "ev": {"TEST0002": {"parkingFree": "N"}, "TEST0001": {"limitYn": "Y", "_why": "현장 확인"}},
        "hide": {"parking": ["999-1-000003@1"], "ev": []},
    }
    stale = bd.apply_overrides(p, e, ov)
    rows = {r[0]: r for r in p}
    assert col(rows["115-2-000017@3150000"], "baseFee") == 100
    assert "999-1-000003@1" not in rows
    assert {r[0]: r for r in e}["TEST0002"][schema.EV_COLS.index("parkingFree")] == "N"
    assert {r[0]: r for r in e}["TEST0001"][schema.EV_ROW_COLS.index("limitYn")] == "Y"  # 제한도 정정 가능
    assert any("B551000" in s and "같아짐" in s for s in stale)
    assert any("없는ID" in s for s in stale)
    assert all("_why" not in json.dumps(r, ensure_ascii=False) for r in p)


# ───────── 검증 ─────────

def _ev_at(sid, lat, lng, addr):
    row = [None] * len(schema.EV_ROW_COLS)
    for k, v in {"statId": sid, "name": sid, "lat": lat, "lng": lng, "addr": addr}.items():
        row[schema.EV_ROW_COLS.index(k)] = v
    return row


def _town(prefix, n, lat, lng, addr):
    return [_ev_at(f"{prefix}{i}", lat + i % 10 * 0.001, lng + i // 10 * 0.001, addr) for i in range(n)]


def test_drop_misplaced_only_when_neighbours_disagree():
    ev = _town("N", 120, 35.01, 126.78, "전남광주통합특별시 나주시 빛가람로 1")
    ev += _town("P", 20, 37.89, 127.20, "경기도 포천시 중앙로 1")
    # 섬: 본토에서 멀지만 이웃이 적어 판단하지 않는다
    ev += [_ev_at("ISLAND", 37.95, 124.72, "경기도 포천시 섬길 1")]
    # 시 경계 너머에 여럿 모여 있는 곳: 진짜 그 자리다
    ev += [_ev_at(f"EDGE{i}", 35.02, 126.79, "경상북도 고령군 다산면 1") for i in range(4)]
    ev += _town("G", 20, 35.72, 128.26, "경상북도 고령군 대가야읍 1")
    ev += [_ev_at("WRONG", 35.017, 126.78, "경기도 포천시 용정경제로 29")]
    ev += [_ev_at("NOADDR", 35.017, 126.78, None)]
    n = len(ev)
    assert bd.drop_misplaced([], ev) == ["WRONG"]
    assert len(ev) == n - 1


def test_region_names_old_and_new():
    assert bd.region_of("전라남도 해남군 해남읍 1") == bd.region_of("전남광주통합특별시 해남군 해남읍 1")
    assert bd.region_of("대구광역시 서구 1") != bd.region_of("대전광역시 서구 1")
    assert bd.region_of("광주광역시 서구 1") == bd.region_of("전남광주통합특별시 서구 1")
    assert bd.region_of("") is None and bd.region_of("주소미상") is None


def test_validate_rules():
    p = bd.normalize_parking(parking_items())
    e = bd.normalize_ev(ev_items())
    assert bd.validate(p, e, {}, min_parking=1) == []
    assert any("최소" in x for x in bd.validate(p, e, {}, min_parking=100))
    assert any("90%" in x for x in bd.validate(p, e, {"parking": 100}, min_parking=1))
    assert any("충전소" in x and "90%" in x for x in bd.validate(p, e, {"ev": 10}, min_parking=1))
    assert any("충전소 0건" in x for x in bd.validate(p, [], {}, min_parking=1, require_ev=True))
    dup = p + [list(p[0])]
    assert any("중복" in x for x in bd.validate(dup, e, {}, min_parking=1))
    miss = [list(r) for r in p]
    miss[0][schema.PARKING_COLS.index("name")] = ""
    assert any("누락" in x for x in bd.validate(miss, e, {}, min_parking=1))
    bad = [list(r) for r in e]
    bad[0][schema.EV_ROW_COLS.index("limitYn")] = "yes"  # 정정값 오타
    assert any("limitYn" in x for x in bd.validate(p, bad, {}, min_parking=1))


def test_next_version():
    d = dt.date(2026, 12, 5)
    assert bd.next_version(None, d) == 2026120500
    assert bd.next_version(2026110500, d) == 2026120500
    assert bd.next_version(2026120500, d) == 2026120501  # 같은 날 재생성
    assert bd.next_version(2026120501, dt.date(2026, 12, 6)) == 2026120600


# ───────── 실행 (SPEC §9 P-1~P-4 를 로컬에서) ─────────

@pytest.fixture
def repo(tmp_path):
    (tmp_path / "overrides.json").write_text('{"parking":{},"ev":{},"hide":{}}')
    return tmp_path


def fake_get(monkeypatch):
    calls = []

    def _get(url, params, timeout=60, retries=3):
        calls.append(params)
        if "EvCharger" in url:
            return (FIX / "ev_page.xml").read_bytes()
        return (FIX / "parking_page.json").read_bytes()
    monkeypatch.setattr(bd, "_get", _get)
    return calls


def test_api_run_then_unchanged(repo, monkeypatch, capsys):
    calls = fake_get(monkeypatch)
    monkeypatch.setenv("DATA_GO_KR_KEY", FAKE_KEY)
    assert bd.run(["--root", str(repo), "--min-parking", "1"], now=NOW) == 0
    v1 = json.loads((repo / "v1/version.json").read_text())
    assert v1["schema"] == 1 and v1["version"] == 2026120500
    assert v1["parking"]["count"] == 5 and v1["ev"]["count"] == 3
    # 옛 앱 계약: ev.json 열은 그대로, 제한은 별도 파일과 version.json 의 evLimit
    ev = json.loads((repo / "v1/ev.json").read_text())
    assert ev["cols"] == schema.EV_COLS and all(len(r) == len(schema.EV_COLS) for r in ev["rows"])
    lb = (repo / "v1/ev_limit.json").read_bytes()
    assert json.loads(lb)["cols"] == schema.EV_LIMIT_COLS
    assert v1["evLimit"]["count"] == 2 and v1["evLimit"]["sha256"] == bd.sha256(lb)
    assert calls[0]["serviceKey"] == FAKE_KEY and calls[0]["type"] == "json"
    before = {f: (repo / "v1" / f).read_bytes() for f in ("parking.json", "ev.json", "ev_limit.json", "version.json")}

    # P-2: 같은 데이터로 다시 돌리면 데이터·version 그대로, status 만 바뀐다
    assert bd.run(["--root", str(repo), "--min-parking", "1"],
                  now=NOW + dt.timedelta(days=30)) == 0
    after = {f: (repo / "v1" / f).read_bytes() for f in before}
    assert before == after
    st = json.loads((repo / "status.json").read_text())
    assert st["result"] == "unchanged" and st["checkedAt"].startswith("2027-01-04")
    # P-4: 키가 출력에 나오지 않는다
    out = capsys.readouterr()
    assert FAKE_KEY not in out.out + out.err


def test_missing_key_fails_and_keeps_files(repo, monkeypatch):
    # P-3
    fake_get(monkeypatch)
    monkeypatch.setenv("DATA_GO_KR_KEY", FAKE_KEY)
    assert bd.run(["--root", str(repo), "--min-parking", "1"], now=NOW) == 0
    before = (repo / "v1/parking.json").read_bytes()
    monkeypatch.delenv("DATA_GO_KR_KEY")
    assert bd.run(["--root", str(repo), "--min-parking", "1"], now=NOW) == 1
    assert (repo / "v1/parking.json").read_bytes() == before
    st = json.loads((repo / "status.json").read_text())
    assert st["result"] == "failed" and "DATA_GO_KR_KEY" in st["message"]


def test_validation_failure_keeps_files(repo, monkeypatch):
    fake_get(monkeypatch)
    monkeypatch.setenv("DATA_GO_KR_KEY", FAKE_KEY)
    assert bd.run(["--root", str(repo), "--min-parking", "1"], now=NOW) == 0
    before = (repo / "v1/version.json").read_bytes()
    assert bd.run(["--root", str(repo), "--min-parking", "100"], now=NOW) == 1
    assert (repo / "v1/version.json").read_bytes() == before


def test_fetch_error_does_not_leak_key(repo, monkeypatch, capsys):
    import urllib.error

    def boom(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 500, "err", {}, None)
    monkeypatch.setattr(bd.urllib.request, "urlopen", boom)
    monkeypatch.setattr(bd.time, "sleep", lambda s: None)
    monkeypatch.setenv("DATA_GO_KR_KEY", FAKE_KEY)
    assert bd.run(["--root", str(repo)], now=NOW) == 1
    out = capsys.readouterr()
    text = out.out + out.err + (repo / "status.json").read_text()
    assert "HTTP 500" in text
    assert FAKE_KEY not in text and "serviceKey" not in text and "data.go.kr" not in text


def test_csv_mode_with_ev_xml(repo):
    rc = bd.run(["--root", str(repo), "--min-parking", "1",
                 "--from-csv", str(FIX / "parking_sample.csv"),
                 "--ev-xml", str(FIX / "ev_page.xml")], now=NOW)
    assert rc == 0
    p = json.loads((repo / "v1/parking.json").read_text())
    assert p["cols"] == schema.PARKING_COLS
    ids = [r[0] for r in p["rows"]]
    assert ids == ["000-1-000001@3860000", "115-2-000017@3150000"]
    assert json.loads((repo / "v1/ev.json").read_text())["cols"] == schema.EV_COLS


def test_csv_mode_keeps_existing_ev(repo):
    (repo / "v1").mkdir()
    shutil.copy(FIX / "ev_page.xml", repo / "x.xml")
    bd.run(["--root", str(repo), "--min-parking", "1", "--from-csv", str(FIX / "parking_sample.csv"),
            "--ev-xml", str(repo / "x.xml")], now=NOW)
    ev_before = (repo / "v1/ev.json").read_bytes()
    lim_before = (repo / "v1/ev_limit.json").read_bytes()
    bd.run(["--root", str(repo), "--min-parking", "1", "--from-csv", str(FIX / "parking_sample.csv")], now=NOW)
    assert (repo / "v1/ev.json").read_bytes() == ev_before
    assert (repo / "v1/ev_limit.json").read_bytes() == lim_before  # 제한 정보도 잃지 않는다


def test_first_run_after_limit_adds_file(repo):
    # 제한 파일이 없던 옛 v1(배포 중인 형태)에서 CSV 모드로 돌려도 충전소는 그대로, 제한 파일은 빈 채로 생긴다
    (repo / "v1").mkdir()
    rows = [r[:len(schema.EV_COLS)] for r in bd.normalize_ev(ev_items())]
    (repo / "v1/ev.json").write_bytes(bd.dump({"cols": schema.EV_COLS, "rows": rows}))
    assert bd.run(["--root", str(repo), "--min-parking", "1",
                   "--from-csv", str(FIX / "parking_sample.csv")], now=NOW) == 0
    assert json.loads((repo / "v1/ev.json").read_text())["rows"] == rows
    assert json.loads((repo / "v1/ev_limit.json").read_text())["rows"] == []
