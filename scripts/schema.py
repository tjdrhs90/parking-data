"""앱과 공유하는 데이터 계약.

열 순서를 바꾸거나 코드값의 뜻을 바꾸면 SCHEMA 를 올린다. 앱은 자기가 아는 값보다
SCHEMA 가 크면 갱신을 받지 않는다(옛 앱이 깨진 데이터를 읽지 않게).
앱 쪽 상수: parking-map `lib/data/data_codec.dart`.
"""

SCHEMA = 1

PARKING_COLS = [
    "id", "name", "se", "type", "lat", "lng", "addr", "slots", "days",
    "wdOpen", "wdClose", "satOpen", "satClose", "holOpen", "holClose",
    "fee", "baseMin", "baseFee", "addMin", "addFee", "dayMin", "dayFee", "monthFee",
    "pay", "note", "tel", "ref",
]

EV_COLS = [
    "statId", "name", "lat", "lng", "addr", "useTime", "busiNm", "busiCall",
    "fast", "slow", "maxKw", "parkingFree", "note", "zcode",
]

# 주차장구분
SE = {"공영": 1, "민영": 2}
# 주차장유형
TYPE = {"노상": 1, "노외": 2, "부설": 3}
# 운영요일 비트
DAY_BITS = {"평일": 1, "토요일": 2, "공휴일": 4}
# 요금정보: 1 무료, 2 유료, 3 혼합, 0 미상
FEE = {"무료": 1, "유료": 2, "혼합": 3, "유료+무료": 3, "무료+유료": 3}

# 한국 좌표 범위. 밖이면 행을 뺀다.
LAT_RANGE = (33.0, 39.0)
LNG_RANGE = (124.0, 132.0)

# 충전기 타입(chgerType) 중 완속으로 보는 코드. 나머지는 급속.
# 활용가이드 v1.25 기준 잠정값: 02 AC완속, 08 DC콤보(완속). 키 발급 후 가이드 원문으로 다시 확인한다.
EV_SLOW_TYPES = {"02", "08"}
