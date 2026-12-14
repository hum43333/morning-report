"""
generate_report.py
매일 새벽 4시에 실행되어 report.json을 생성합니다.
"""

import json
import os
import datetime
import requests
from bs4 import BeautifulSoup
from zoneinfo import ZoneInfo

import icalendar
import recurring_ical_events

# ── 설정 ──────────────────────────────────────────────
# 한국/일본 표준시 (UTC+9). 둘 다 같은 시간대지만 명확하게 KST/JST 둘 다 표시.
KST = ZoneInfo("Asia/Seoul")
now       = datetime.datetime.now(KST)
today     = now.date()
yesterday = today - datetime.timedelta(days=1)
tomorrow  = today + datetime.timedelta(days=1)

# 다가올 일요일. 오늘이 일요일이면 "오늘"이 아니라 다음 주 일요일(+7).
# (주일 당일에는 그날 전례를 이미 보고 있으므로, 미리 보는 의미가 있는
#  다음 주일의 독서·복음을 가져온다.)
# Python의 weekday(): 월=0 ... 일=6
_days_until_sunday = (6 - today.weekday()) % 7 or 7
next_sunday = today + datetime.timedelta(days=_days_until_sunday)

WEATHER_API_KEY = os.environ.get("WEATHER_API_KEY", "")

ICAL_URLS = [
    "https://p33-caldav.icloud.com/published/2/MTAwMzk4NDcwNTEwMDM5OIKMqbxDECSm4-w6pcPcOCIVP58eGmQm8cjZa9KDDBF9vv8SoApAB7gMPuYjpGnH98fB8YWpMvUQeizQXhsRZYU",
    "https://p33-caldav.icloud.com/published/2/MTAwMzk4NDcwNTEwMDM5OIKMqbxDECSm4-w6pcPcOCJrKUsO_AW5w6v0v7oNHYHd5WsV_bMsDk3ACrtnjpxRLabjLsx6CvWdC053Tr3Ss-g",
    "https://p33-caldav.icloud.com/published/2/MTAwMzk4NDcwNTEwMDM5OIKMqbxDECSm4-w6pcPcOCL-WdRUZNC9M2efypMusaAxOrdpLbYaR1k0kC7y_jLkePUEckPoFCXcbO9OSoe0tAQ",
    "https://p33-caldav.icloud.com/published/2/MTAwMzk4NDcwNTEwMDM5OIKMqbxDECSm4-w6pcPcOCIoHyRjBOE4G3iJ_M_buNvEZ002XGdl5_L-zSwB2nVANnvgPEFdRe6Br16WHVu4Ipc",
    "https://p33-caldav.icloud.com/published/2/MTAwMzk4NDcwNTEwMDM5OIKMqbxDECSm4-w6pcPcOCKfMnmOVmqGDC8rvy7RkR9ttHeHkOs1HcsaMSF6tViJlgCHQCsV2zJ1gSjmaCPg6Ow",
    "https://calendar.google.com/calendar/ical/ko.south_korea%23holiday%40group.v.calendar.google.com/public/basic.ics",
    "https://calendars.icloud.com/holidays/jp_ja.ics",
]

# ── 날씨 ──────────────────────────────────────────────
def get_weather():
    """OpenWeatherMap API로 오늘 아침/낮/저녁 날씨 가져오기 (나가노 기준)"""
    if not WEATHER_API_KEY:
        return {"morning": "날씨 API 키 없음", "afternoon": "", "evening": ""}
    try:
        url = (
            "https://api.openweathermap.org/data/2.5/forecast"
            f"?q=Nagano,JP&appid={WEATHER_API_KEY}&units=metric&lang=kr"
        )
        r = requests.get(url, timeout=10)
        data = r.json()

        targets = {"morning": 6, "afternoon": 12, "evening": 18}
        result = {}

        for key, target_hour in targets.items():
            best = None
            best_diff = 999
            for item in data.get("list", []):
                dt = datetime.datetime.fromtimestamp(item["dt"], tz=KST)
                if dt.date() != today:
                    continue
                diff = abs(dt.hour - target_hour)
                if diff < best_diff:
                    best_diff = diff
                    best = item

            if best:
                desc = best["weather"][0]["description"]
                temp = round(best["main"]["temp"])
                main = best["weather"][0]["main"].lower()
                if "rain" in main or "drizzle" in main or "thunderstorm" in main:
                    label = "비"
                elif "cloud" in main:
                    label = "흐림"
                elif "snow" in main:
                    label = "눈"
                else:
                    label = "맑음"
                result[key] = f"{label} ({desc}, {temp}°C)"
            else:
                result[key] = "정보 없음"

        return result
    except Exception as e:
        return {"morning": f"날씨 오류: {e}", "afternoon": "", "evening": ""}


# ── 성무일도 ───────────────────────────────────────────
# 성무일도 시간대별 stype 파라미터 (catholic.or.kr)
#
# 사이트의 동작 규칙:
#   - 평일·주일·대축일 당일: stype=mo / ev / ni 로 그날 페이지에서 받음
#   - 토요일이나 평일 중 대축일 전날: 그날 페이지에 ev/ni가 아예 없음.
#     다음날(주일·대축일) 페이지로 가서 stype=ev1(제1저녁기도) /
#     stype=ni1(제1후 끝기도) 로 받아야 함.
#
# 폴백 동작:
#   1차: 당일 날짜의 stype=ev (또는 ni)로 시도
#   실패 시: 다음날 날짜의 stype=ev1 (또는 ni1)로 폴백
#     ← fallback_day_offset = +1 이 그 "다음날" 의미
LITURGY_TYPES = {
    "morning": {
        "stype": "mo",
        "fallback_stype": None,
        "fallback_day_offset": 0,
        "label": "아침기도",
    },
    "evening": {
        "stype": "ev",
        "fallback_stype": "ev1",
        "fallback_day_offset": 1,   # 폴백 시 다음날 페이지를 봄
        "label": "저녁기도",
    },
    "night": {
        "stype": "ni",
        "fallback_stype": "ni1",
        "fallback_day_offset": 1,   # 폴백 시 다음날 페이지를 봄
        "label": "끝기도",
    },
}

# 각 stype의 본문 헤더(테이블 첫 셀)에 나타나는 이름.
# 매칭은 공백을 모두 제거한 뒤 비교하므로, "아침 기도" 같은 공백 변형도 자동 처리됨.
#   ev  → "저녁기도" (주일·대축일 당일)
#   ev1 → "제1저녁기도" (주일·대축일 전날)
#   ni  → "끝기도" (주일·대축일 당일; 네비게이션에선 "제2후 끝기도"로 표시되지만 본문은 그냥 "끝기도")
#   ni1 → "제1후 끝기도" (주일·대축일 전날). 단, 사이트가 본문 헤더를
#         네비게이션 라벨과 별개로 단순 "끝기도"로 통일해 표시할 수 있어 둘 다 후보로 등록.
#   ev1도 동일한 이유로 단순 "저녁기도"도 후보에 포함.
_LITURGY_TABLE_HEADERS = {
    "mo":  ["아침기도"],
    "ev":  ["저녁기도"],
    "ev1": ["제1저녁기도", "저녁기도"],
    "ni":  ["끝기도"],
    "ni1": ["제1후 끝기도", "끝기도"],
}

# 성무일도 페이지에 등장할 수 있는 모든 기도 시간 이름 (본문 끝 감지용).
# 본문 추출 중 다른 시간대 이름이 나오면 거기서 끊는다.
_ALL_LITURGY_SECTIONS = [
    "초대송", "독서기도", "아침기도", "삼시경", "낮기도",
    "육시경", "구시경", "저녁기도", "끝기도",
    "제1저녁기도", "제1후 끝기도",
    "제2저녁기도", "제2후 끝기도",
]

# 본문 끝(=푸터 시작)을 알리는 키워드
_LITURGY_FOOTER_MARKERS = [
    "이용약관", "개인정보취급방침", "ⓒ GoodNews", "ⓒGoodNews",
    "goodnews@", "(구)성경쓰기", "미사/기도서", "글자크기",
    "내 교구", "전체메뉴", "성무일도 ⓒ", "한국천주교중앙협의회",
    "GTM-", "googletagmanager",
]


def _fetch_liturgy_one(target_date, stype, label):
    """성무일도 한 종류(아침/저녁/끝)의 본문을 추출 (텍스트 기반).

    HTML 구조(<table>/<ul>/<dl>)에 의존하지 않고 페이지 전체 텍스트를 분석한다.

    전략:
    1) 페이지에서 기도 이름이 나오는 모든 줄을 찾는다 (네비게이션 + 실제 헤더 모두).
    2) 각 위치 뒤에 따라오는 본문 길이를 잰다.
    3) 본문이 가장 긴 위치를 진짜 헤더로 선택 (네비게이션 뒤에는 본문이 거의 없음).
    4) 본문 끝은 "다른 기도 시간 이름이 나오는 줄" 또는 "푸터 키워드"에서 끊는다.

    공백 정규화로 "아침 기도" vs "아침기도" 같은 표기 차이를 모두 처리한다.
    """
    headers = {"User-Agent": "Mozilla/5.0"}
    url = (
        f"https://maria.catholic.or.kr/mi_pr/sungmu/sungmu.asp"
        f"?menu=sungmu&sunseo=1&gomonth={target_date.strftime('%Y-%m-%d')}&stype={stype}"
    )
    r = requests.get(url, headers=headers, timeout=15)
    r.encoding = "utf-8"
    soup = BeautifulSoup(r.text, "html.parser")

    # 공백을 모두 제거하는 정규화 함수
    def _norm(s):
        return "".join(s.split())

    expected_norm = [_norm(n) for n in _LITURGY_TABLE_HEADERS.get(stype, [label])]
    all_sections_norm = [_norm(n) for n in _ALL_LITURGY_SECTIONS]

    # 페이지 전체 텍스트를 줄 단위로 분리
    full_text = soup.get_text(separator="\n")
    lines = [ln.strip() for ln in full_text.splitlines()]

    # ── 기도 이름이 나오는 모든 줄 찾기 ──
    candidate_starts = []
    for i, line in enumerate(lines):
        if not line:
            continue
        if _norm(line) in expected_norm:
            candidate_starts.append(i)

    if not candidate_starts:
        return f"{label} 본문을 찾지 못했습니다. (헤더 미발견)"

    # ── 네비게이션 메뉴 안의 후보 필터링 ──
    # 페이지 상단의 네비게이션은 "초대송, 독서기도, 아침기도, ..., 끝기도" 식으로
    # 기도 이름이 연달아 나옴. 어떤 후보의 바로 다음 비어있지 않은 줄이
    # 또 다른 기도 시간 이름이면 그 후보는 네비게이션 안이라고 본다.
    def _is_in_navigation(idx):
        for j in range(idx + 1, len(lines)):
            if not lines[j]:
                continue
            return _norm(lines[j]) in all_sections_norm
        return False

    non_nav_candidates = [c for c in candidate_starts if not _is_in_navigation(c)]
    # 본문 후보가 하나라도 있으면 그것만 사용. 다 네비게이션처럼 보이면 원래 목록 사용
    if non_nav_candidates:
        candidate_starts = non_nav_candidates

    # ── 각 후보에서 본문 끝까지의 길이 측정, 가장 긴 본문을 가진 후보를 선택 ──
    best_start = None
    best_end = None
    best_content_size = 0

    for cand in candidate_starts:
        content_start = cand + 1
        content_end = len(lines)

        for j in range(content_start, len(lines)):
            line = lines[j]
            if not line:
                continue
            line_norm = _norm(line)
            # 다른 기도 시간 이름이 나오면 끝
            if line_norm in all_sections_norm and line_norm not in expected_norm:
                content_end = j
                break
            # 푸터 키워드가 나오면 끝
            if any(m in line for m in _LITURGY_FOOTER_MARKERS):
                content_end = j
                break

        # 본문 크기 (의미 있는 줄의 글자수 합)
        size = sum(len(lines[k]) for k in range(content_start, content_end) if lines[k])

        if size > best_content_size:
            best_content_size = size
            best_start = content_start
            best_end = content_end

    # 너무 짧으면 (네비게이션 부분만 잡힌 것으로 추정) 실패
    if best_start is None or best_content_size < 100:
        return f"{label} 본문을 찾지 못했습니다. (본문 너무 짧음: {best_content_size}자)"

    # 결과에 헤더(기도 이름 줄)도 포함 — 사용자가 어떤 기도인지 알 수 있게
    header_line_idx = best_start - 1
    result_lines = [lines[header_line_idx]] + [ln for ln in lines[best_start:best_end] if ln]

    if not result_lines:
        return f"{label} 본문이 비어 있습니다."

    return "\n".join(result_lines)


def get_liturgy(kind="morning", target_date=None):
    """성무일도 본문 추출 (실패 시 자동 재시도 + 자동 폴백 시도).

    kind: "morning"(아침기도) / "evening"(저녁기도) / "night"(끝기도)
    target_date: 대상 날짜 (기본값 = 오늘)

    동작:
    1) 기본 stype으로 fetch (예: evening → stype=ev, 당일 날짜)
    2) 결과가 짧으면 같은 (날짜+stype)으로 최대 3번 재시도 (사이트 일시 장애 대비)
    3) 그래도 실패하면 폴백 stype + 폴백 날짜(다음날)로 자동 전환
       → 토요일이나 평일 대축일 전날은 그날 페이지에 ev/ni가 없고,
         다음날(주일·대축일) 페이지에 ev1/ni1이 있기 때문.
    4) 폴백도 동일하게 최대 3번 재시도
    """
    import time
    if target_date is None:
        target_date = today
    cfg = LITURGY_TYPES.get(kind, LITURGY_TYPES["morning"])

    MIN_LENGTH = 200          # 이보다 짧으면 실패로 간주
    MAX_TRIES  = 3            # 같은 시도 안에서의 최대 횟수
    WAIT_SEC   = 5            # 재시도 전 대기 시간(초)

    # 시도 순서: 1차(기본 stype + 당일) → 폴백 (폴백 stype + 다음날)
    # 각 항목은 (날짜, stype) 튜플
    attempts_chain = [(target_date, cfg["stype"])]
    if cfg.get("fallback_stype"):
        offset = cfg.get("fallback_day_offset", 0)
        fb_date = target_date + datetime.timedelta(days=offset)
        attempts_chain.append((fb_date, cfg["fallback_stype"]))

    last_result = ""
    last_error  = None

    for chain_idx, (try_date, stype) in enumerate(attempts_chain):
        is_fallback = (chain_idx > 0)
        if is_fallback:
            print(f"{cfg['label']}: 1차 실패, 폴백으로 전환 "
                  f"(날짜 {try_date.strftime('%Y-%m-%d')}, stype={stype})")

        for attempt in range(1, MAX_TRIES + 1):
            try:
                result = _fetch_liturgy_one(try_date, stype, cfg["label"])
                last_result = result
                # 본문이 충분히 길면 성공
                if result and len(result) >= MIN_LENGTH and "찾지 못했습니다" not in result:
                    tag = "폴백" if is_fallback else "1차"
                    print(f"{cfg['label']}: {tag} 시도({try_date.strftime('%Y-%m-%d')}, "
                          f"stype={stype})의 {attempt}번째에서 성공 ({len(result)}자)")
                    return result
                # 짧으면 재시도
                print(f"{cfg['label']}: ({try_date.strftime('%Y-%m-%d')}, stype={stype}) "
                      f"{attempt}번째 시도 결과가 짧음 ({len(result)}자)")
            except Exception as e:
                last_error = e
                print(f"{cfg['label']}: ({try_date.strftime('%Y-%m-%d')}, stype={stype}) "
                      f"{attempt}번째 시도 예외 - {e}")
            if attempt < MAX_TRIES:
                time.sleep(WAIT_SEC)

        # 같은 (날짜+stype)에서 MAX_TRIES 다 썼으면 다음 시도(폴백)로 진행

    # 모든 시도 다 실패한 경우
    if last_result:
        print(f"{cfg['label']}: 모든 시도 실패, 마지막 결과 사용")
        return last_result
    return f"{cfg['label']} 오류: {last_error}" if last_error else f"{cfg['label']} 본문을 찾지 못했습니다."


# ── 오늘의 복음 ────────────────────────────────────────
def get_gospel(target_date=None):
    """catholic.or.kr 미사 페이지에서 독서/복음 스크래핑."""
    import re
    if target_date is None:
        target_date = today
    result = {"reading1": "", "reading2": "", "gospel": ""}
    try:
        date_str = target_date.strftime("%Y-%m-%d")
        url = (
            f"https://maria.catholic.or.kr/mi_pr/missa/missa.asp"
            f"?menu=missa&gomonth={date_str}&missatype=DA"
        )
        headers = {"User-Agent": "Mozilla/5.0"}
        r = requests.get(url, headers=headers, timeout=15)
        r.encoding = r.apparent_encoding or "utf-8"
        soup = BeautifulSoup(r.text, "html.parser")

        raw = soup.get_text(separator="\n")
        lines = [l.strip() for l in raw.splitlines() if l.strip()]

        date_pattern = re.compile(r"\d{4}년 \d+월 \d+일")
        target_year  = target_date.strftime("%Y년")
        target_month = str(target_date.month) + "월"
        target_day   = str(target_date.day) + "일"
        body_start = 0
        for i, line in enumerate(lines):
            if (date_pattern.search(line) and target_year in line
                    and target_month in line and target_day in line):
                body_start = i
                break
        else:
            for i, line in enumerate(lines):
                if date_pattern.search(line):
                    body_start = i
                    break

        lines = lines[body_start:]

        sections = {"reading1": [], "reading2": [], "gospel": []}
        current = None
        reading1_done = False

        for line in lines:
            if "제1독서" in line and current is None and not reading1_done:
                current = "reading1"
                sections["reading1"].append(line)
                continue
            if "제2독서" in line and current is None:
                current = "reading2"
                sections["reading2"].append(line)
                continue
            if ("✠" in line or "거룩한 복음입니다" in line) and current != "gospel":
                current = "gospel"
                sections["gospel"].append(line)
                continue

            if current == "reading1":
                if "주님의 말씀입니다" in line or "하느님 감사합니다" in line:
                    sections["reading1"].append(line)
                    current = None
                    reading1_done = True
                elif any(kw in line for kw in ["화답송", "알렐루야", "복음 환호송", "제2독서"]):
                    current = None
                    reading1_done = True
                else:
                    sections["reading1"].append(line)
            elif current == "reading2":
                if "주님의 말씀입니다" in line or "하느님 감사합니다" in line:
                    sections["reading2"].append(line)
                    current = None
                elif any(kw in line for kw in ["화답송", "알렐루야", "복음 환호송"]):
                    current = None
                else:
                    sections["reading2"].append(line)
            elif current == "gospel":
                sections["gospel"].append(line)
                if "그리스도님, 찬미합니다" in line:
                    current = None
                    break

        result["reading1"] = "\n".join(sections["reading1"])
        result["reading2"] = "\n".join(sections["reading2"])
        result["gospel"]   = "\n".join(sections["gospel"])

    except Exception as e:
        result["reading1"] = f"복음 오류: {e}"
    return result


# ── iCloud / Google 캘린더 ─────────────────────────────
def _fetch_all_calendars():
    """모든 캘린더 URL에서 ical 데이터를 받아 파싱한 Calendar 객체 리스트를 반환."""
    headers = {"User-Agent": "Mozilla/5.0"}
    calendars = []
    for ical_url in ICAL_URLS:
        try:
            r = requests.get(ical_url, headers=headers, timeout=15)
            r.encoding = "utf-8"
            cal = icalendar.Calendar.from_ical(r.text)
            calendars.append(cal)
        except Exception as e:
            print(f"캘린더 URL 오류: {ical_url[:60]}... → {e}")
    return calendars


def _format_event(component, target_date):
    """ical 이벤트 컴포넌트 1개를 '12:00 제목' 또는 '종일 제목' 형태로 변환."""
    summary = str(component.get("SUMMARY", "(제목 없음)"))
    dtstart = component.get("DTSTART")
    if dtstart is None:
        return f"- {summary}"

    value = dtstart.dt

    # 종일 일정: dtstart가 date 타입 (시간 없음)
    if isinstance(value, datetime.date) and not isinstance(value, datetime.datetime):
        return f"종일 {summary}"

    # 시간 있는 일정: datetime 타입
    if isinstance(value, datetime.datetime):
        # tzinfo가 없으면 한국 시간으로 간주, 있으면 한국 시간으로 변환
        if value.tzinfo is None:
            local = value.replace(tzinfo=KST)
        else:
            local = value.astimezone(KST)
        # 변환 후 날짜가 target_date와 다르면 종일/넘치는 일정으로 처리
        if local.date() != target_date:
            return f"종일 {summary}"
        return f"{local.strftime('%H:%M')} {summary}"

    return f"- {summary}"


def get_calendar_events(date: datetime.date) -> list:
    """여러 ical 캘린더에서 해당 날짜의 일정(반복 일정 포함)을 가져온다."""
    try:
        calendars = _fetch_all_calendars()
        if not calendars:
            return ["일정 없음"]

        # 한국 시간 기준 그날의 0시 ~ 다음 날 0시 범위
        start_dt = datetime.datetime.combine(date, datetime.time(0, 0), tzinfo=KST)
        end_dt   = start_dt + datetime.timedelta(days=1)

        seen = set()  # (시작시각문자열, 제목) 중복 제거용
        result = []

        for cal in calendars:
            try:
                events = recurring_ical_events.of(cal).between(start_dt, end_dt)
            except Exception as e:
                print(f"이벤트 전개 오류: {e}")
                continue

            for ev in events:
                line = _format_event(ev, date)
                key = line  # 동일 표시 줄을 중복으로 보고 합침
                if key in seen:
                    continue
                seen.add(key)
                result.append(line)

        result.sort()
        print(f"{date} 일정 {len(result)}개")
        return result if result else ["일정 없음"]

    except Exception as e:
        return [f"캘린더 오류: {e}"]


# ── 신문 RSS ───────────────────────────────────────────
def get_news(paper_key: str) -> list:
    """각 신문사 RSS에서 기사 제목 3개 추출"""
    rss_urls = {
        "hankyoreh": "https://www.hani.co.kr/rss/",
        "chosun":    "https://www.chosun.com/arc/outboundfeeds/rss/?outputType=xml",
        "donga":     "https://rss.donga.com/total.xml",
    }
    url = rss_urls.get(paper_key)
    if not url:
        return ["RSS 주소 없음"]
    try:
        headers = {"User-Agent": "Mozilla/5.0"}
        r = requests.get(url, headers=headers, timeout=10)
        soup = BeautifulSoup(r.content, "xml")
        items = soup.find_all("item")[:3]
        return [item.find("title").get_text(strip=True) for item in items if item.find("title")]
    except Exception as e:
        return [f"오류: {e}"]





# ── 안경(Web Reader)용 HTML 생성 ──────────────────────────
# Web Reader는 r.jina.ai 같은 본문 추출기로 페이지 본문을 텍스트화하여 안경에 표시.
# 핵심 원칙:
#   1. 자바스크립트 의존 NO → 모든 콘텐츠가 HTML에 미리 박혀 있어야 함
#   2. 단순한 의미적 HTML (h1/h2/p) 사용 → 본문 추출이 정확함
#   3. 6개 섹션을 별도 HTML 파일로 → 안경에 각각 따로 등록 가능

def html_escape(s):
    """HTML 특수문자 escape."""
    if s is None:
        return ""
    return (str(s)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;"))


def strip_leading_label(text, label):
    """본문 첫 줄이 소제목과 같으면 그 줄을 떼어낸다.

    가톨릭 사이트에서 가져온 독서 본문은 첫 줄이 "제1독서"처럼 소제목과
    같은 경우가 있어, 우리가 붙인 <h2> 소제목과 겹쳐 두 번 보였다.
    첫 줄이 소제목과 다르면(예: 주일 독서의 안내문) 그대로 둔다.
    """
    if not text:
        return text
    lines = text.split("\n")
    target = "".join(str(label).split())
    for i, ln in enumerate(lines):
        if not ln.strip():
            continue
        if "".join(ln.split()) == target:
            return "\n".join(lines[:i] + lines[i + 1:])
        break
    return text


def text_to_paragraphs_html(text):
    """줄바꿈이 들어있는 텍스트를 <p> 태그로 감싼 HTML로 변환.
    빈 줄 단위로 단락을 나누고, 단락 내부의 줄바꿈은 <br>로 보존.
    """
    if not text:
        return "<p>정보 없음</p>"
    paragraphs = []
    current = []
    for line in text.split("\n"):
        if line.strip() == "":
            if current:
                paragraphs.append("\n".join(current))
                current = []
        else:
            current.append(line)
    if current:
        paragraphs.append("\n".join(current))
    if not paragraphs:
        return "<p>정보 없음</p>"
    return "\n".join(
        "<p>" + html_escape(p).replace("\n", "<br>") + "</p>"
        for p in paragraphs
    )


def write_section_page(filename, title, body_html, date_str, generated_at=None):
    """안경(Web Reader)용 개별 섹션 HTML 파일 작성.

    Web Reader 친화적 구조:
    - <article> 안에 본문이 모두 들어 있음
    - 자바스크립트 없음
    - 단순한 의미적 태그만 사용
    - 페이지 하단에 "생성 시각"을 표시해서 안경에서도 갱신 여부를 확인 가능
    """
    gen_at = generated_at or ""
    html = f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{html_escape(title)} ({html_escape(date_str)})</title>
<meta name="description" content="{html_escape(title)} - {html_escape(date_str)}">
<style>
body {{ font-family: sans-serif; max-width: 700px; margin: 20px auto; padding: 0 20px; line-height: 1.7; color: #222; }}
h1 {{ font-size: 1.6em; border-bottom: 2px solid #333; padding-bottom: 0.3em; }}
h2 {{ font-size: 1.2em; margin-top: 1.5em; color: #333; }}
.meta {{ color: #888; font-size: 0.9em; margin-bottom: 1.5em; }}
.genat {{ color: #aaa; font-size: 0.8em; margin-top: 2em; border-top: 1px solid #ddd; padding-top: 0.5em; }}
p {{ margin: 0.8em 0; }}
</style>
</head>
<body>
<article>
<h1>{html_escape(title)}</h1>
<p class="meta">{html_escape(date_str)}</p>
{body_html}
<p class="genat">생성 시각: {html_escape(gen_at)}</p>
</article>
</body>
</html>
"""
    os.makedirs("glasses", exist_ok=True)
    path = f"glasses/{filename}"
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    # 진단 로그: 실제로 파일이 쓰여졌는지 확인 (사이즈/존재 여부)
    actual_size = os.path.getsize(path)
    print(f"  [write] {path}: {actual_size}바이트, 본문 {len(body_html)}자")
    return actual_size


# ── Web Scope 전용 (J방식: 세로줄 구분) ──────────────────
# Web Scope는 <br>/<p> 등 모든 줄바꿈을 무시하고 텍스트를 한 줄로 흘려보낸 뒤
# 화면 너비에 맞춰 자동 줄바꿈만 한다. 특수 유니코드(·, 전각공백)를 넣으면
# 본문 추출이 실패한다. 테스트 결과 세로줄(|)은 본문에 정상 표시되므로,
# 줄과 줄 사이를 " | " 로 구분해 문장 경계를 눈으로 알아볼 수 있게 한다.
_WS_SEP = " | "

def text_to_webscope_html(text):
    """줄바꿈이 든 텍스트를 Web Scope용 한 단락 HTML로 변환.
    각 줄을 " | "로 이어 붙인다(빈 줄은 건너뜀). 태그 줄바꿈은 쓰지 않는다.
    """
    if not text:
        return "<p>정보 없음</p>"
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    if not lines:
        return "<p>정보 없음</p>"
    joined = _WS_SEP.join(html_escape(ln) for ln in lines)
    return f"<p>{joined}</p>"


def write_webscope_page(filename, title, body_html, date_str, generated_at=None):
    """Web Scope용 개별 섹션 HTML을 webscope/ 폴더에 작성.

    구조는 Glance용(write_section_page)과 같되, 저장 위치만 webscope/.
    본문은 text_to_webscope_html로 만든 '한 단락 + 세로줄 구분' 형태를 기대.
    """
    gen_at = generated_at or ""
    html = f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{html_escape(title)} ({html_escape(date_str)})</title>
<meta name="description" content="{html_escape(title)} - {html_escape(date_str)}">
<style>
body {{ font-family: sans-serif; max-width: 700px; margin: 20px auto; padding: 0 20px; line-height: 1.7; color: #222; }}
h1 {{ font-size: 1.6em; border-bottom: 2px solid #333; padding-bottom: 0.3em; }}
h2 {{ font-size: 1.2em; margin-top: 1.5em; color: #333; }}
.meta {{ color: #888; font-size: 0.9em; margin-bottom: 1.5em; }}
.genat {{ color: #aaa; font-size: 0.8em; margin-top: 2em; border-top: 1px solid #ddd; padding-top: 0.5em; }}
p {{ margin: 0.8em 0; }}
</style>
</head>
<body>
<article>
<h1>{html_escape(title)}</h1>
<p class="meta">{html_escape(date_str)}</p>
{body_html}
<p class="genat">생성 시각: {html_escape(gen_at)}</p>
</article>
</body>
</html>
"""
    os.makedirs("webscope", exist_ok=True)
    path = f"webscope/{filename}"
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    actual_size = os.path.getsize(path)
    print(f"  [webscope] {path}: {actual_size}바이트, 본문 {len(body_html)}자")
    return actual_size


def build_webscope_pages(report):
    """report로부터 Web Scope 전용 HTML을 webscope/ 폴더에 만든다.

    Glance용 build_glasses_pages와 내용은 같지만:
    - 줄 구분을 <br> 대신 " | "(세로줄)로 처리 (text_to_webscope_html)
    - 저장 위치가 webscope/
    - 안경에는 메인 목록 URL(webscope/index.html) 하나만 등록하면
      Web Scope가 커서 이동으로 각 항목에 들어갈 수 있음
    """
    date_str = report["date"]
    gen_at = report.get("generated_at", "")
    print(f"[WebScope] 생성 시작: date={date_str}")

    # 성무일도 3종
    lit_morning = report.get("liturgy_morning") or report.get("liturgy", "")
    lit_evening = report.get("liturgy_evening", "")
    lit_night   = report.get("liturgy_night", "")
    write_webscope_page("02-liturgy.html", "오늘의 성무일도 (아침기도)",
                        text_to_webscope_html(lit_morning), date_str, gen_at)
    write_webscope_page("02-liturgy-evening.html", "오늘의 성무일도 (저녁기도)",
                        text_to_webscope_html(lit_evening), date_str, gen_at)
    write_webscope_page("02-liturgy-night.html", "오늘의 성무일도 (끝기도)",
                        text_to_webscope_html(lit_night), date_str, gen_at)

    # 3~4-1. 복음(오늘/내일/주일)
    def gospel_to_ws_html(g):
        if not g:
            return "<p>정보 없음</p>"
        parts = []
        if g.get("reading1"):
            parts.append("<h2>제1독서</h2>")
            parts.append(text_to_webscope_html(g["reading1"]))
        if g.get("reading2"):
            parts.append("<h2>제2독서</h2>")
            parts.append(text_to_webscope_html(g["reading2"]))
        if g.get("gospel"):
            parts.append("<h2>복음</h2>")
            parts.append(text_to_webscope_html(g["gospel"]))
        return "\n".join(parts) if parts else "<p>정보 없음</p>"

    write_webscope_page("03-gospel.html", "오늘의 복음",
                        gospel_to_ws_html(report.get("gospel")), date_str, gen_at)
    write_webscope_page("04-gospel-tomorrow.html", "내일의 복음",
                        gospel_to_ws_html(report.get("gospel_tomorrow")), date_str, gen_at)

    sunday_date_str = report.get("gospel_next_sunday_date", "")
    sunday_body = gospel_to_ws_html(report.get("gospel_next_sunday"))
    if sunday_date_str:
        sunday_body = (f'<p class="meta">해당 주일: {html_escape(sunday_date_str)}</p>\n'
                       + sunday_body)
    write_webscope_page("07-gospel-sunday.html", "주일의 복음",
                        sunday_body, date_str, gen_at)

    # 목록 페이지 (Web Scope는 이 URL 하나만 등록하면 됨)
    index_html = f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<title>모닝 리포트 (Web Scope용)</title>
<style>
body {{ font-family: sans-serif; max-width: 700px; margin: 20px auto; padding: 0 20px; line-height: 1.7; }}
li {{ margin: 0.5em 0; }}
</style>
</head>
<body>
<h1>모닝 리포트</h1>
<p>{html_escape(date_str)}</p>
<ol>
<li><a href="02-liturgy.html">오늘의 성무일도 (아침기도)</a></li>
<li><a href="02-liturgy-evening.html">오늘의 성무일도 (저녁기도)</a></li>
<li><a href="02-liturgy-night.html">오늘의 성무일도 (끝기도)</a></li>
<li><a href="03-gospel.html">오늘의 복음</a></li>
<li><a href="04-gospel-tomorrow.html">내일의 복음</a></li>
<li><a href="07-gospel-sunday.html">주일의 복음</a></li>
</ol>
</body>
</html>
"""
    os.makedirs("webscope", exist_ok=True)
    with open("webscope/index.html", "w", encoding="utf-8") as f:
        f.write(index_html)
    print("[WebScope] webscope/ 폴더 생성 완료 (성무일도 3종 + 복음 3종 + 목록)")


# ── 안경 앱 미리보기 대응 ──────────────────────────────────
# 안경 앱(KR Community Reader)은 본문의 첫 한 화면을 '미리보기'로 먼저 보여주고,
# 그다음 화면부터 본문을 처음부터 다시 펼친다. 그래서 본문 첫머리
# (기도의 "하느님, 날 구하소서 ~ 아멘. 알렐루야." 등)가 두 번 반복돼 보였다.
# 본문 맨 앞에 한 화면 분량의 표지를 넣어, 미리보기가 집어가는 부분이
# 본문이 아니라 표지가 되게 한다.
# (2026-10 성무일도 3종에 적용 → 복음 3종에도 확대 적용)
_WEEKDAY_KO = ["월", "화", "수", "목", "금", "토", "일"]


def glasses_lead_html(category, short_title, date_str, generated_at="", extra=""):
    """안경 페이지 본문 맨 앞에 넣을 표지 블록 HTML.

    category   : "성무일도" / "복음" 같은 큰 구분
    short_title: "아침기도", "오늘의 복음" 같은 항목 이름
    extra      : 필요하면 한 줄 더 (예: 주일의 복음의 "해당 주일 2026-10-18")
    """
    date_line = str(date_str)
    try:
        y, m, d = (int(x) for x in str(date_str).split("-"))
        date_line = f"{date_str} {_WEEKDAY_KO[datetime.date(y, m, d).weekday()]}요일"
    except Exception:
        pass

    lines = [category, date_line, short_title]
    if extra:
        lines.append(extra)
    if generated_at:
        lines.append(f"생성 {generated_at}")
    # 절취선 한 줄. 안경 앱이 미리보기로 집어가는 분량(관찰값 약 110자)을
    # 채워야 본문 첫 줄이 미리보기에 끼어들지 않으므로, 선을 길게 둔다.
    # 화면에서는 두세 줄로 접혀 보인다.
    lines.append("- " * 33)
    return "<p>" + "<br>".join(html_escape(ln) for ln in lines) + "</p>\n"


def build_glasses_pages(report):
    """report 딕셔너리로부터 안경(Glance/Web Reader)용 HTML을 만든다.

    각 파일은 안경에 따로 등록할 수 있는 독립 페이지.
    안경에 등록된 URL이 곧 본문을 직접 표시하는 페이지.
    """
    date_str = report["date"]      # 예: "2026-06-09"
    gen_at = report.get("generated_at", "")
    print(f"[안경 페이지] 생성 시작: date={date_str}, generated_at={gen_at}")

    # ── 1. 오늘의 날씨 ──
    w = report.get("weather", {})
    if isinstance(w, str):
        weather_body = f"<p>{html_escape(w)}</p>"
    else:
        parts = []
        for key, label in [("morning", "아침"), ("afternoon", "낮"), ("evening", "저녁")]:
            val = (w or {}).get(key) or "정보 없음"
            parts.append(f"<h2>{html_escape(label)}</h2>")
            parts.append(f"<p>{html_escape(val)}</p>")
        weather_body = "\n".join(parts)
    write_section_page("01-weather.html", "오늘의 날씨", weather_body, date_str, gen_at)

    # ── 2. 성무일도 (아침/저녁/끝 3종) ──
    # 하위 호환: liturgy_morning 없으면 기존 liturgy 사용
    lit_morning = report.get("liturgy_morning") or report.get("liturgy", "")
    lit_evening = report.get("liturgy_evening", "")
    lit_night   = report.get("liturgy_night", "")

    # 진단 로그: 받은 본문 길이를 미리 확인
    print(f"[안경 페이지] 성무일도 본문 길이 — 아침: {len(lit_morning)}자, "
          f"저녁: {len(lit_evening)}자, 끝기도: {len(lit_night)}자")

    write_section_page("02-liturgy.html", "오늘의 성무일도 (아침기도)",
                       glasses_lead_html("성무일도", "아침기도", date_str, gen_at)
                       + text_to_paragraphs_html(lit_morning), date_str, gen_at)
    write_section_page("02-liturgy-evening.html", "오늘의 성무일도 (저녁기도)",
                       glasses_lead_html("성무일도", "저녁기도", date_str, gen_at)
                       + text_to_paragraphs_html(lit_evening), date_str, gen_at)
    write_section_page("02-liturgy-night.html", "오늘의 성무일도 (끝기도)",
                       glasses_lead_html("성무일도", "끝기도", date_str, gen_at)
                       + text_to_paragraphs_html(lit_night), date_str, gen_at)

    # ── 3. 오늘의 복음 ──
    def gospel_to_html(g):
        if not g:
            return "<p>정보 없음</p>"
        parts = []
        for field, label in (("reading1", "제1독서"),
                             ("reading2", "제2독서"),
                             ("gospel",   "복음")):
            if g.get(field):
                parts.append(f"<h2>{label}</h2>")
                parts.append(
                    text_to_paragraphs_html(strip_leading_label(g[field], label)))
        return "\n".join(parts) if parts else "<p>정보 없음</p>"

    write_section_page("03-gospel.html", "오늘의 복음",
                       glasses_lead_html("복음", "오늘의 복음", date_str, gen_at)
                       + gospel_to_html(report.get("gospel")), date_str, gen_at)

    # ── 4. 내일의 복음 ──
    write_section_page("04-gospel-tomorrow.html", "내일의 복음",
                       glasses_lead_html("복음", "내일의 복음", date_str, gen_at)
                       + gospel_to_html(report.get("gospel_tomorrow")), date_str, gen_at)

    # ── 4-1. 주일의 복음 (다가올 일요일) ──
    # 제목은 다른 메뉴와 동일하게 "주일의 복음"만. (write_section_page가
    # 자동으로 뒤에 (생성날짜)를 붙이므로 여기서 날짜를 넣으면 괄호가 중복되어
    # Glance가 제목을 파싱하지 못함.) 대신 다가올 일요일 날짜는 본문 맨 위에 표시.
    sunday_date_str = report.get("gospel_next_sunday_date", "")
    sunday_extra = f"해당 주일 {sunday_date_str}" if sunday_date_str else ""
    sunday_body = (glasses_lead_html("복음", "주일의 복음", date_str, gen_at,
                                     extra=sunday_extra)
                   + gospel_to_html(report.get("gospel_next_sunday")))
    write_section_page("07-gospel-sunday.html", "주일의 복음",
                       sunday_body, date_str, gen_at)

    # ── 5. 일정 ── (안경 메뉴에서는 사용 안 함. 코드는 보존만)
    cal = report.get("calendar", {}) or {}
    cal_parts = []
    for key, label in [("yesterday", "어제"), ("today", "오늘"), ("tomorrow", "내일")]:
        events = [e for e in (cal.get(key) or []) if e and e.strip() != "일정 없음"]
        cal_parts.append(f"<h2>{html_escape(label)}</h2>")
        if events:
            for e in events:
                cal_parts.append(f"<p>{html_escape(e)}</p>")
        else:
            cal_parts.append("<p>일정 없음</p>")
    write_section_page("05-calendar.html", "일정",
                       "\n".join(cal_parts), date_str, gen_at)

    # ── 6. 주요 신문 기사 ──
    news = report.get("news", {}) or {}
    paper_names = {
        "hankyoreh": "한겨레",
        "chosun":    "조선일보",
        "donga":     "동아일보",
    }
    news_parts = []
    seen = set()
    for key in ["hankyoreh", "chosun", "donga"]:
        if key not in news:
            continue
        display = paper_names.get(key, key)
        if display in seen:
            continue
        seen.add(display)
        articles_list = news.get(key) or []
        news_parts.append(f"<h2>{html_escape(display)}</h2>")
        if articles_list:
            for i, t in enumerate(articles_list, 1):
                news_parts.append(f"<p>{i}. {html_escape(t)}</p>")
        else:
            news_parts.append("<p>정보 없음</p>")
    write_section_page("06-news.html", "주요 신문 기사",
                       "\n".join(news_parts), date_str, gen_at)

    # ── 안내용 인덱스 (사용자가 어떤 URL이 있는지 확인용) ──
    index_html = f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<title>모닝 리포트 - 안경용 페이지 목록</title>
<style>
body {{ font-family: sans-serif; max-width: 700px; margin: 20px auto; padding: 0 20px; line-height: 1.7; }}
li {{ margin: 0.5em 0; }}
code {{ background: #f0f0f0; padding: 2px 6px; border-radius: 3px; font-size: 0.9em; }}
</style>
</head>
<body>
<h1>모닝 리포트 - 안경용 페이지 목록</h1>
<p>{html_escape(date_str)}</p>
<p>아래 URL을 안경의 Web Reader 앱에 각각 따로 등록하세요.</p>
<ol>
<li><a href="01-weather.html">오늘의 날씨</a></li>
<li><a href="02-liturgy.html">오늘의 성무일도 (아침기도)</a></li>
<li><a href="02-liturgy-evening.html">오늘의 성무일도 (저녁기도)</a></li>
<li><a href="02-liturgy-night.html">오늘의 성무일도 (끝기도)</a></li>
<li><a href="03-gospel.html">오늘의 복음</a></li>
<li><a href="04-gospel-tomorrow.html">내일의 복음</a></li>
<li><a href="07-gospel-sunday.html">주일의 복음</a></li>
<li><a href="06-news.html">주요 신문 기사</a></li>
</ol>
</body>
</html>
"""
    os.makedirs("glasses", exist_ok=True)
    with open("glasses/index.html", "w", encoding="utf-8") as f:
        f.write(index_html)

    # ── 최종 검증: 모든 파일이 잘 만들어졌고 크기가 충분한지 확인 ──
    print("[안경 페이지] 최종 파일 검증 시작...")
    expected_files = [
        "01-weather.html", "02-liturgy.html", "02-liturgy-evening.html",
        "02-liturgy-night.html", "03-gospel.html", "04-gospel-tomorrow.html",
        "07-gospel-sunday.html",
        "05-calendar.html", "06-news.html", "index.html",
    ]
    problems = []
    for fn in expected_files:
        path = f"glasses/{fn}"
        if not os.path.exists(path):
            problems.append(f"  ❌ {path} 파일이 없음")
            continue
        size = os.path.getsize(path)
        if size < 500:  # 너무 작은 파일 (최소 HTML 골격만 있는 수준)
            problems.append(f"  ⚠️ {path} 너무 작음 ({size}바이트)")
        else:
            print(f"  ✅ {path} OK ({size}바이트)")
    if problems:
        print("[안경 페이지] 문제 발견:")
        for p in problems:
            print(p)
    else:
        print("[안경 페이지] 모든 파일 정상 생성 완료!")

    print("glasses/ 폴더에 안경(Web Reader)용 HTML 6개 + 안내 페이지 1개 생성 완료!")


# ── 메인 ───────────────────────────────────────────────
# ── 굿뉴스 사이트 일시 장애 대비: 몇 분 기다렸다가 다시 가져오기 ──────────
# 새벽 3시대에 가끔(2026-09-27, 11-17, 12-15) 굿뉴스 사이트가 본문 없는 페이지를
# 돌려줘서 성무일도 3종과 복음이 모두 실패한 적이 있다(같은 실행의 날씨·뉴스는 정상).
# get_liturgy 안의 재시도는 5초 간격이라 이런 장애를 넘기지 못하므로,
# 여기서 분 단위로 기다렸다가 실패한 항목만 다시 가져온다.
SITE_RETRY_ROUNDS = 4      # 처음 1번 + 재시도 3번
SITE_RETRY_WAIT   = 5 * 60 # 재시도 사이 대기(초)


def _liturgy_ok(text):
    return bool(text) and len(text) >= 200 and "찾지 못했습니다" not in text and "오류:" not in text


def _gospel_ok(g):
    g = g or {}
    return bool(g.get("gospel")) and not str(g.get("reading1", "")).startswith("복음 오류")


def fetch_catholic_with_retry():
    """성무일도 3종 + 복음 3종을 가져온다.

    아침기도나 오늘 복음이 실패하면(=사이트 전체 장애로 보이는 경우) 몇 분 기다렸다가
    실패한 항목만 다시 가져온다. 끝기도만 실패하는 날(토요일 등)처럼 사이트 장애가 아닌
    경우에는 기다리지 않는다.
    """
    import time
    jobs = {
        "liturgy_morning":    (lambda: get_liturgy("morning"), _liturgy_ok),
        "liturgy_evening":    (lambda: get_liturgy("evening"), _liturgy_ok),
        "liturgy_night":      (lambda: get_liturgy("night"),   _liturgy_ok),
        "gospel":             (lambda: get_gospel(today),       _gospel_ok),
        "gospel_tomorrow":    (lambda: get_gospel(tomorrow),    _gospel_ok),
        "gospel_next_sunday": (lambda: get_gospel(next_sunday), _gospel_ok),
    }
    results = {}
    pending = list(jobs)
    for rnd in range(1, SITE_RETRY_ROUNDS + 1):
        for key in pending:
            results[key] = jobs[key][0]()
        pending = [k for k in jobs if not jobs[k][1](results[k])]
        if not pending:
            print(f"굿뉴스 항목: {rnd}번째 시도에서 모두 성공")
            break
        site_down = ("liturgy_morning" in pending) or ("gospel" in pending)
        if not site_down:
            print(f"굿뉴스 항목: 일부만 실패({', '.join(pending)}) - 사이트 장애가 아니므로 기다리지 않음")
            break
        if rnd < SITE_RETRY_ROUNDS:
            print(f"굿뉴스 사이트 장애로 보임 ({rnd}번째 시도 실패: {', '.join(pending)}) "
                  f"- {SITE_RETRY_WAIT // 60}분 뒤 다시 시도")
            time.sleep(SITE_RETRY_WAIT)
        else:
            print(f"굿뉴스 항목: {SITE_RETRY_ROUNDS}번 시도했지만 실패({', '.join(pending)}) - 마지막 결과 사용")
    return results


def main():
    global now
    print("리포트 생성 시작...")

    # 성무일도 3종 + 복음 3종 (굿뉴스 사이트 장애 시 몇 분 간격으로 재시도)
    catholic = fetch_catholic_with_retry()
    # 재시도로 시간이 지났을 수 있으므로 생성 시각을 지금으로 갱신
    now = datetime.datetime.now(KST)
    liturgy_morning = catholic["liturgy_morning"]
    liturgy_evening = catholic["liturgy_evening"]
    liturgy_night   = catholic["liturgy_night"]

    report = {
        "date":            today.strftime("%Y-%m-%d"),
        "generated_at":    now.strftime("%Y-%m-%d %H:%M:%S"),
        "weather":         get_weather(),
        "liturgy":         liturgy_morning,   # 하위 호환용 (기존 아침기도)
        "liturgy_morning": liturgy_morning,
        "liturgy_evening": liturgy_evening,
        "liturgy_night":   liturgy_night,
        "gospel":          catholic["gospel"],
        "gospel_tomorrow": catholic["gospel_tomorrow"],
        "gospel_next_sunday":      catholic["gospel_next_sunday"],
        "gospel_next_sunday_date": next_sunday.strftime("%Y-%m-%d"),
        "calendar": {
            "yesterday": get_calendar_events(yesterday),
            "today":     get_calendar_events(today),
            "tomorrow":  get_calendar_events(tomorrow),
        },
        "news": {
            "hankyoreh": get_news("hankyoreh"),
            "chosun":    get_news("chosun"),
            "donga":     get_news("donga"),
        }
    }

    with open("report.json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print("report.json 생성 완료!")

    # 안경(Web Reader)용 HTML 생성
    # 오류가 나도 그냥 넘어가지 말고, 오류 내용을 파일로 남겨서 다음에 진단 가능하게.
    try:
        build_glasses_pages(report)
        # 성공했으면 기존 오류 로그 파일 제거
        if os.path.exists("glasses/_error.log"):
            try:
                os.remove("glasses/_error.log")
            except Exception:
                pass
    except Exception as e:
        import traceback
        err_msg = (
            f"안경용 HTML 생성 오류 발생\n"
            f"시각: {now.strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"오류: {e}\n\n"
            f"상세:\n{traceback.format_exc()}\n"
        )
        # 1) GitHub Actions 로그에 눈에 띄게 출력
        print("=" * 60)
        print("!!! 안경용 HTML 생성 실패 !!!")
        print(err_msg)
        print("=" * 60)
        # 2) glasses/_error.log 파일로 남겨서 나중에 확인 가능
        # (Python이 정상 종료해야 daily.yml의 git push가 이어서 실행되고,
        #  이 로그 파일이 GitHub에 올라가 사용자가 확인할 수 있다)
        try:
            os.makedirs("glasses", exist_ok=True)
            with open("glasses/_error.log", "w", encoding="utf-8") as f:
                f.write(err_msg)
        except Exception:
            pass

    # Web Scope 전용 HTML 생성 (webscope/ 폴더). Glance용과 독립적으로 처리.
    try:
        build_webscope_pages(report)
    except Exception as e:
        import traceback
        print("=" * 60)
        print("!!! Web Scope용 HTML 생성 실패 !!!")
        print(f"오류: {e}")
        print(traceback.format_exc())
        print("=" * 60)


if __name__ == "__main__":
    main()
