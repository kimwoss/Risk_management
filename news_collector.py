"""
뉴스 수집 공통 모듈
Streamlit App과 Standalone Monitor가 공유하는 뉴스 수집 로직
"""
import os
import re
import time
import urllib.parse
import json
import difflib
from datetime import datetime, timezone, timedelta
from html import escape, unescape
import pandas as pd
import requests
import xml.etree.ElementTree as ET
from bs4 import BeautifulSoup

# 환경변수 로드
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ======================== 유틸리티 함수 ========================

# 원본 print 저장
_original_print = print

def safe_print(*args, **kwargs):
    """Windows cp949 인코딩 에러 방지용 안전한 print"""
    try:
        _original_print(*args, **kwargs)
    except (UnicodeEncodeError, OSError):
        # 이모지 제거 후 재시도
        try:
            safe_args = []
            for arg in args:
                if isinstance(arg, str):
                    # 이모지 및 특수문자 제거
                    safe_arg = arg.encode('ascii', 'ignore').decode('ascii')
                    safe_args.append(safe_arg)
                else:
                    safe_args.append(arg)
            _original_print(*safe_args, **kwargs)
        except:
            # 그래도 실패하면 무시
            pass

# 전역 print를 safe_print로 오버라이드
print = safe_print

# ======================== 상수 설정 ========================

DATA_FOLDER = os.path.abspath("data")
NEWS_DB_FILE = os.path.join(DATA_FOLDER, "news_monitor.csv")
SENT_CACHE_FILE = os.path.join(DATA_FOLDER, "sent_articles_cache.json")
PENDING_QUEUE_FILE = os.path.join(DATA_FOLDER, "pending_articles.json")  # Pending 큐 파일
API_USAGE_FILE = os.path.join(DATA_FOLDER, "api_usage.json")
STATE_FILE = os.path.join(DATA_FOLDER, "monitor_state.json")
MAX_SENT_CACHE = 10000  # 캐시 크기 제한 (약 4-5일분 커버, 기존 500개에서 확대)
MAX_API_CALLS_PER_DAY = 25000  # 네이버 API 일일 할당량
API_QUOTA_WARNING_THRESHOLD = 20000  # 80% 도달 시 경고 (25000의 80%)
MAX_PENDING_RETRY = 5  # Pending 큐 최대 재시도 횟수
# 봇 상태 파일(발송 이력·기사 DB 등)이 있는 브랜치. main에 두면 저장소가 끝없이 커진다(scripts/bot_data.sh 참고).
BOT_DATA_BRANCH = os.getenv("BOT_DATA_BRANCH", "bot-data")

# 같은 사건 중복 발송 차단 (자세한 경위는 _title_key 참고)
SENT_TITLES_FILE = os.path.join(DATA_FOLDER, "sent_titles.json")
DUP_TITLE_WINDOW_HOURS = 6   # 이 시간 안에 비슷한 제목을 보냈으면 중복으로 본다
DUP_TITLE_RATIO = 0.85       # 정규화 제목 유사도 임계 (실측 튜닝, 아래 참고)
DUP_TITLE_MIN_LEN = 10       # 너무 짧은 제목은 오탐 위험이 커서 검사하지 않는다
DUP_WORD_RATIO = 0.40        # 포스코 외 기사: 제목 '단어' 겹침 임계 (아래 근거 참고)

# ── 텔레그램 발송에서 제외할 무관 카테고리 ──────────────────────────
# [2026-09-21] 담당자 요청: "[속보] 등 유사 기사가 계속 와서 모니터링이 피곤하다.
#   포스코인터내셔널 입장에서 정말 상관없는 연예 카테고리 같은 걸 발라내는 게 의미 있다."
#   실측(텔레그램 3일치 2,062건): 아래 카테고리가 426건(21%)이고 포스코 언급은 0건이었다.
#   ※ 웹 뉴스 목록에는 그대로 남는다. 텔레그램 알림만 거른다.
IRRELEVANT_CATEGORIES = {
    "스포츠": ["아시안게임", "올림픽", "금메달", "은메달", "동메달", "프로야구", "KBO", "K리그",
             "선수권", "야구", "축구", "농구", "배구", "골프", "테니스", "정구", "사이클",
             "유도", "레슬링", "태권도", "국가대표", "대표팀", "선수단", "4강", "8강",
             "결승전", "예선", "AG "],
    "연예": ["배우", "가수", "아이돌", "드라마", "예능", "앨범", "컴백", "열애", "이혼", "재혼",
            "소속사", "연예", "콘서트", "시청률", "넷플릭스", "유튜버", "방송인", "팬미팅", "개그맨"],
    "사건사고": ["화재", "분신", "사망", "숨져", "숨진", "체포", "검거", "마약", "음주운전",
               "성추행", "추행", "폭행", "절도", "살해", "흉기", "실종", "붕괴", "추락",
               "교통사고", "뺑소니", "멧돼지", "성폭행", "보이스피싱", "납치", "방화", "시신", "현행범"],
    "증시단타": ["VI 발동", "상한가", "하한가", "장초반", "특징주", "코스피", "코스닥", "나스닥",
               "다우", "52주", "상승 출발", "하락 출발", "개장", "공모주", "주가 급등", "주가 급락"],
    "정치일반": ["지지율", "기자회견", "인사청문", "청문회", "특검", "탄핵", "여야", "국민의힘",
               "민주당", "최고위", "원내대표", "의원총회", "당대표", "사의 표명", "자진사퇴",
               "사퇴", "임명", "의원", "청와대", "후보자", "개각", "비서실장", "대변인",
               "국정감사", "국감", "내란", "공천", "검찰총장", "법무장관", "대법관", "헌재",
               "구속기소", "권한쟁의"],
    "부동산": ["청약", "분양", "입주", "재건축", "재개발", "아파트값", "집값", "전셋값"],
}

# 이 단어가 제목에 하나라도 있으면 카테고리와 무관하게 발송한다(누락 방지 장치).
# 실측 예: '포스코 노조 위원장 골프 논란에 파업 보상안 30만원?' 은 '골프'로 스포츠에 걸리지만
#   '포스코'·'노조'·'파업' 덕분에 살아남는다.
CATEGORY_EXEMPT_TERMS = [
    "포스코", "POSCO", "제철", "스틸러스", "드래곤즈", "철강", "이차전지", "리튬", "니켈",
    "희토류", "광물", "중대재해", "산업재해", "노조", "파업", "LNG", "가스", "석유",
    "통상", "관세", "수출", "수입", "무역", "종합상사", "공급망", "에너지", "원전", "전력",
    "반도체", "배터리", "조선", "방산", "협정", "FTA",
]
# 수집 단계에서 이미 '사고'+'공장' 교집합으로 걸러진 키워드. 제목에 화재·사망·붕괴가 들어가는 게
# 정상이므로 사건사고 카테고리 차단을 적용하면 정작 감시 대상 기사가 텔레그램에서 빠진다.
CATEGORY_BYPASS_KEYWORDS = {"광양", "포항"}
PENDING_TTL_HOURS = 48  # Pending 큐 TTL (48시간)

# 모니터링 키워드 설정 (단일 진실 공급원)
#
# [2026-08-26] 담당자가 앱에서 키워드를 직접 편집할 수 있도록 외부 파일(data/keywords.json)을
#   지원한다. 파일이 있으면 그 값을, 없거나 손상됐으면 아래 하드코딩 기본값을 쓴다.
#   → 파일을 못 읽어도 수집이 멈추지 않는다(안전한 폴백).
#   keywords.json은 비공개 데이터 저장소(Risk_management_data)에 보관되며,
#   앱은 private_data.ensure_private_data()가, Actions는 워크플로 단계가 내려받는다.
KEYWORDS_FILE = os.path.join(DATA_FOLDER, "keywords.json")

DEFAULT_KEYWORDS = [
    # ── 직접 (T1) ──
    "포스코인터내셔널",
    "POSCO INTERNATIONAL",
    "포스코인터",
    # ── 그룹·계열사 (T1~T3) ──
    "포스코홀딩스",
    "포스코이앤씨",
    "포스코퓨처엠",
    "포스코DX",
    "포스코에어솔루션",
    "포스코모빌리티솔루션",
    "포스코플로우",
    "포스코스틸리온",
    "포스코엠텍",
    # ── 사업·자산·JV·브랜드 (T2~T3) ──
    "삼척블루파워",
    "구동모터코어",
    "미얀마 LNG",
    "미얀마 가스전",
    "알래스카 LNG",
    "세넥스에너지",
    "리엘리먼트",
    "광양 LNG",
    "광양",
    "포항",
    "우크라이나 곡물터미널",
    "포스코인터내셔널 대우",   # 대우 브랜드 가전 라이선스 (단독 '대우'는 노이즈)
    "포스코인터내셔널 팜",     # PT.PAR 등 팜 사업
    # ── 정책·복합 테마 쿼리 (T3) ──
    "대미투자특별법",
    # NOTE: "포스코인터내셔널 XXX", "포스코 XXX" 형태의 복합 쿼리는 제거함(2026-08).
    #   AND 검색이라 광역 쿼리('포스코인터내셔널' / '포스코')가 동일 기사를 이미 수집한다
    #   (3분 주기 최신 50건 → 누락 사실상 없음). 유일한 손실은 세부 해시태그 뿐이라,
    #   API 할당량 절감(하루 ~5천 회)을 위해 생략. 필요 시 여기 다시 추가.
    # ── 범용 (T4, 마지막) ──
    "포스코",
]

# "포스코" 범용 버킷에서는 '포스코인터내셔널' 계열만 제외 → 인터내셔널 태그로 귀속.
# 그 외 계열사(이앤씨·홀딩스 등)는 '포스코'도 함께 잡고, 중복 시 tag_priority가
# 태그 우선순위(포스코인터내셔널 > 포스코 > 계열사)에 따라 표시 태그를 결정한다.
DEFAULT_EXCLUDE_KEYWORDS = [
    "포스코인터내셔널",
    "POSCO INTERNATIONAL",
    "포스코인터",
]


# ── 고정 키워드 (편집 불가) ──────────────────────────────────────
# 아래 키워드들은 코드에 전용 필터 로직이 붙어 있어, 목록에서 빠지면 수집 정확도가 깨진다.
#   · "포스코"                : 제목에 있을 때만 수집 + 계열사(EXCLUDE_KEYWORDS) 제외 + 부동산 노이즈 제외
#   · "포스코인터내셔널"       : 제목·요약 정확 매칭 (토큰 분해로 인한 오검출 차단)
#   · "포스코모빌리티솔루션"   : 제목·요약 정확 매칭
#   · "포스코플로우"          : 제목·요약 정확 매칭
#   · "POSCO INTERNATIONAL", "포스코인터"
#                            : EXCLUDE_KEYWORDS와 tag_priority가 이들을 전제로 태그를 결정
# → 담당자 UI에서는 잠금 표시하고, 설정 파일에서 누락돼도 아래 로직이 항상 복원한다.
LOCKED_KEYWORDS = [
    "포스코인터내셔널",
    "POSCO INTERNATIONAL",
    "포스코인터",
    "포스코모빌리티솔루션",
    "포스코",
]
# [2026-09-04] '포스코플로우'는 담당자 요청으로 고정 해제(편집 가능).
#   apply_keyword_filters의 전용 정확매칭 분기는 그대로 두므로, 다시 등록하면 동일하게 동작한다.


def load_keyword_config() -> dict:
    """키워드 설정 로드. data/keywords.json이 유효하면 그 값을, 아니면 기본값을 쓴다.

    반환: {"keywords": [...], "exclude_keywords": [...], "priority": {kw: int},
           "source": "file"|"default", "updated_at": str|None}
    어떤 오류에도 예외를 던지지 않는다 — 설정 파일 문제로 수집이 멈추면 안 되기 때문.
    """
    cfg = {
        "keywords": list(DEFAULT_KEYWORDS),
        "exclude_keywords": list(DEFAULT_EXCLUDE_KEYWORDS),
        "priority": {},
        "source": "default",
        "updated_at": None,
    }
    try:
        if not os.path.exists(KEYWORDS_FILE):
            return cfg
        with open(KEYWORDS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        kws = [str(k).strip() for k in (data.get("keywords") or []) if str(k).strip()]
        if not kws:                      # 빈 목록이면 전 키워드 수집이 멈춤 → 기본값 유지
            print("[KEYWORDS] keywords.json의 키워드가 비어 있음 - 기본값 사용")
            return cfg
        # 중복 제거(입력 순서 보존)
        seen, uniq = set(), []
        for k in kws:
            if k not in seen:
                seen.add(k); uniq.append(k)
        # 고정 키워드는 파일에서 빠져 있어도 항상 복원한다.
        # (설정 파일이 잘못 편집돼도 전용 필터 로직이 대상 없이 도는 일을 막는다)
        restored = [k for k in LOCKED_KEYWORDS if k not in seen]
        if restored:
            print(f"[KEYWORDS] 고정 키워드 자동 복원: {restored}")
        cfg["keywords"] = restored + uniq
        ex = [str(k).strip() for k in (data.get("exclude_keywords") or []) if str(k).strip()]
        if ex:
            cfg["exclude_keywords"] = ex
        pr = data.get("priority") or {}
        cfg["priority"] = {str(k): int(v) for k, v in pr.items() if str(v).lstrip("-").isdigit()}
        cfg["source"] = "file"
        cfg["updated_at"] = data.get("updated_at")
        print(f"[KEYWORDS] keywords.json 로드: {len(uniq)}개 (updated_at={cfg['updated_at']})")
    except Exception as e:
        print(f"[KEYWORDS] keywords.json 로드 실패 - 기본값 사용: {e}")
    return cfg


# ── 유입량이 매우 큰 범용 태그 ─────────────────────────────────────
# [2026-09-04] 담당자가 '[단독]', '[속보]'를 단독 키워드로 등록해 목록이 무너진 사고에서 도입.
#   증상: 최신 기사 상단이 통일교 특검·SS501 등 포스코와 무관한 기사로 뒤덮이고(상위 50건 중 36건),
#         정작 포스코 기사는 200행 창에서 밀려났다.
#   원인: apply_keyword_filters의 기타-키워드 분기는 "키워드 문자열이 제목/요약에 있는가"만 본다.
#         '[단독]'은 모든 단독 기사 제목에 그대로 들어가므로 100% 통과한다.
#   실측(네이버 API, 2026-09-04 14:56 KST):
#         '[단독]' 시간당 약 118건 유입, 최신 100건 중 포스코 언급 0건
#         '[속보]' 시간당 약  27건 유입, 최신 100건 중 포스코 언급 0건
#         → 합계 약 145건/시간. 200행 목록이 약 83분이면 무관 기사로 가득 찬다.
#   [2026-09-04 담당자 결정] 속보·단독 기사도 업무상 파악해야 하므로 '차단'하지 않는다.
#         → 등록은 허용하되, 추가 시점에 유입량과 부작용을 경고해 담당자가 알고 쓰게 한다.
#         회사 범위를 주고 싶으면 '포스코 [단독]'처럼 조합하면 된다(토큰 전부 매칭).
BROAD_KEYWORDS = {
    "[단독]", "[속보]", "[종합]", "[영상]", "[포토]", "[사진]", "[전문]",
    "단독", "속보", "종합", "뉴스", "기사", "오늘",
}

_MIN_KEYWORD_LEN = 2


# ── 제목 매칭 전용 키워드 (인물 이름 등) ─────────────────────────────
# [2026-10-07] '장인화' 등록 후 담당자 제보: "장인화 기사가 잘 안 보인다".
#   실측(DB 600행): '장인화' 태그 40건 중 제목에 이름이 있는 기사는 9건뿐이고, 31건은 요약에만
#   이름이 나오는 기사였다(예: 'CEO 브랜드평판 TOP30' 명단 나열). 인물 이름은 다른 기사 본문에
#   스치듯 자주 등장하므로, 요약 매칭을 허용하면 정작 그 인물이 주인공인 기사가 묻힌다.
#   → 여기 등록된 키워드는 '제목'에 있을 때만 수집한다(담당자 결정).
TITLE_ONLY_KEYWORDS = {"장인화"}


def keyword_in_title_only(keyword: str) -> bool:
    return str(keyword).strip() in TITLE_ONLY_KEYWORDS


def validate_keyword(keyword: str, existing: list[str] | None = None) -> tuple[bool, str, str]:
    """등록하려는 키워드를 검사한다. (ok, 오류사유, 경고문) 반환.

    수집기와 UI가 같은 규칙을 쓰도록 여기 한 곳에만 둔다.
    ok=False는 저장을 막는 오류, warn은 저장은 되지만 알려야 할 부작용이다.
    """
    kw = (keyword or "").strip()
    if not kw:
        return False, "키워드가 비어 있습니다.", ""
    if len(kw) < _MIN_KEYWORD_LEN:
        return False, "키워드는 2자 이상이어야 합니다.", ""
    if existing and kw in existing:
        return False, f"'{kw}'는 이미 등록되어 있습니다.", ""

    tokens = [t for t in kw.split() if t]
    if tokens and all(t in BROAD_KEYWORDS for t in tokens):
        return True, "", (
            f"'{kw}'는 포스코와 무관한 기사까지 함께 들어옵니다. "
            f"회사 범위를 주려면 '포스코 {kw}'처럼 조합할 수 있습니다."
        )
    return True, "", ""


_KEYWORD_CONFIG = load_keyword_config()

# 기존 임포터(streamlit_app, standalone_monitor)가 그대로 쓰도록 동일한 이름을 유지한다.
KEYWORDS = _KEYWORD_CONFIG["keywords"]
EXCLUDE_KEYWORDS = _KEYWORD_CONFIG["exclude_keywords"]
# 파일에 우선순위가 지정된 키워드는 standalone_monitor가 이 값을 우선 사용한다.
KEYWORD_PRIORITY_OVERRIDE = _KEYWORD_CONFIG["priority"]

# 수집 설정
MAX_ITEMS_PER_RUN = 450  # 키워드 확장(약 33개)에 맞춰 상향 — 키워드당 약 13건

# 표시 DB 보관 상한 (행당 약 456바이트 실측 → 600행 ≈ 270KB, 3분마다 커밋해도 부담 없음)
MAX_DB_ROWS = 600            # 전체 상한
MAX_ROWS_PER_KEYWORD = 40    # 키워드 1개가 목록을 독점하지 못하도록 하는 상한


def tag_priority(keyword: str) -> int:
    """중복 기사 dedup 시 표시 태그 우선순위 (낮을수록 우선).

    포스코인터내셔널(0) > 포스코(1) > 그 외 계열사·자산·테마(2).
    같은 URL이 여러 키워드로 중복 검출될 때, 우선순위가 높은 태그가 표시되도록 한다.
    """
    k = str(keyword)
    if "포스코인터" in k or "POSCO INTERNATIONAL" in k.upper():
        return 0
    if k == "포스코" or k.startswith("포스코 "):   # 범용 '포스코' + "포스코 전기로" 등 복합쿼리
        return 1
    return 2

# 전송된 기사 URL 추적 (메모리 캐시)
_sent_articles_cache = set()


# ======================== 헬퍼 함수 ========================

def _naver_headers():
    """Naver API 인증 헤더"""
    cid = os.getenv("NAVER_CLIENT_ID", "")
    csec = os.getenv("NAVER_CLIENT_SECRET", "")
    if not cid or not csec:
        print(f"[WARNING] 네이버 API 키가 없습니다. 환경변수를 확인해주세요.")
    return {"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": csec}


def _clean_text(s: str) -> str:
    """HTML 태그 및 공백 정리"""
    if not s:
        return ""
    s = unescape(s)
    s = re.sub(r"</?b>", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _normalize_url(url: str) -> str:
    """
    URL 정규화 - 중복 체크를 위해 URL을 표준 형식으로 변환
    - 쿼리 파라미터 보존 (중요! 많은 뉴스 사이트가 쿼리로 기사 구분)
    - 프로토콜 통일 (http → https)
    - 끝 슬래시 제거
    """
    try:
        if not url:
            return ""
        parsed = urllib.parse.urlparse(url)

        # 1. 프로토콜 통일 (http → https)
        scheme = "https" if parsed.scheme in ["http", "https"] else parsed.scheme

        # 2. 쿼리 파라미터 보존 (기사 ID 구분을 위해 필수)
        query = f"?{parsed.query}" if parsed.query else ""

        # 3. 끝 슬래시 제거
        path = parsed.path.rstrip("/")

        # 4. 정규화된 URL 생성
        normalized = f"{scheme}://{parsed.netloc}{path}{query}"
        return normalized
    except Exception as e:
        print(f"[WARNING] URL 정규화 실패: {url} - {e}")
        return url


def _publisher_from_link(u: str) -> str:
    """뉴스 원문 URL에서 매체명을 통일해서 반환"""
    try:
        host = urllib.parse.urlparse(u).netloc.lower().replace("www.", "")
        if not host:
            return ""

        # 서브도메인 정확 매핑
        host_map = {
            "en.yna.co.kr": "연합뉴스",
            "news.kbs.co.kr": "KBS",
            "news.mtn.co.kr": "MTN",
            "starin.edaily.co.kr": "이데일리",
            "sports.donga.com": "동아일보",
            "biz.heraldcorp.com": "헤럴드경제",
            "daily.hankooki.com": "데일리한국",
            "news.dealsitetv.com": "딜사이트TV",
        }
        if host in host_map:
            return host_map[host]

        # 기본 도메인(eTLD+1) 추출
        parts = host.split(".")
        if len(parts) >= 3 and parts[-1] == "kr" and parts[-2] in {
            "co","or","go","ne","re","pe","ac","hs","kg","sc",
            "seoul","busan","incheon","daegu","daejeon","gwangju","ulsan",
            "gyeonggi","gangwon","chungbuk","chungnam","jeonbuk","jeonnam",
            "gyeongbuk","gyeongnam","jeju"
        }:
            base = ".".join(parts[-3:])
        else:
            base = ".".join(parts[-2:])

        # 기본 도메인 → 매체명 매핑
        base_map = {
            "yna.co.kr": "연합뉴스", "kbs.co.kr": "KBS", "joins.com": "중앙일보",
            "donga.com": "동아일보", "heraldcorp.com": "헤럴드경제", "edaily.co.kr": "이데일리",
            "ajunews.com": "아주경제", "newspim.com": "뉴스핌", "news1.kr": "뉴스1",
            "etoday.co.kr": "이투데이", "asiae.co.kr": "아시아경제", "nocutnews.co.kr": "노컷뉴스",
            "munhwa.com": "문화일보", "segye.com": "세계일보", "hankooki.com": "한국일보",
            "dt.co.kr": "디지털타임스", "ekn.kr": "에너지경제", "businesskorea.co.kr": "비즈니스코리아",
            "ferrotimes.com": "철강금속신문", "thepublic.kr": "더퍼블릭", "tf.co.kr": "더팩트",
            "straightnews.co.kr": "스트레이트뉴스", "smartfn.co.kr": "스마트경제", "sisacast.kr": "시사캐스트",
            "sateconomy.co.kr": "시사경제", "safetynews.co.kr": "안전신문", "rpm9.com": "RPM9",
            "pointdaily.co.kr": "포인트데일리", "newsworker.co.kr": "뉴스워커", "newsdream.kr": "뉴스드림",
            "nbntv.co.kr": "NBN뉴스", "megaeconomy.co.kr": "메가경제", "mediapen.com": "미디어펜",
            "job-post.co.kr": "잡포스트", "irobotnews.com": "로봇신문사", "ifm.kr": "경인방송",
            "gpkorea.com": "글로벌오토뉴스", "energydaily.co.kr": "에너지데일리",
            "cstimes.com": "컨슈머타임스", "bizwatch.co.kr": "비즈워치", "autodaily.co.kr": "오토데일리",

            # 추가 언론사 (2025-11-20)
            "newslock.co.kr": "뉴스락", "mbn.co.kr": "MBN", "kpenews.com": "KPE",
            "koreatimes.co.kr": "코리아타임스", "korea.kr": "대한민국 정책브리핑",
            "investchosun.com": "인베스트조선", "goodnews1.com": "GOODTV", "aitimes.kr": "AI타임스",
            # 추가 언론사 (2025-12-02)
            "worklaw.co.kr": "워크로", "vop.co.kr": "민중의소리", "thefairnews.co.kr": "더페어뉴스",
            "newsway.co.kr": "뉴스웨이", "newsfreezone.co.kr": "뉴스프리존", "mtn.co.kr": "머니투데이방송",
            "kyongbuk.co.kr": "경북일보", "klnews.co.kr": "물류신문", "geconomy.co.kr": "G경제",
            "enetnews.co.kr": "이넷뉴스", "dkilbo.com": "대경일보", "dailysportshankook.co.kr": "데일리스포츠한국",
            "dailysecu.com": "데일리시큐", "ceoscoredaily.com": "CEO스코어데일리", "apparelnews.co.kr": "어패럴뉴스",
            # 추가 언론사 (2025-12-17)
            "theviewers.co.kr": "더뷰어스", "suwonilbo.kr": "수원일보", "smedaily.co.kr": "중소기업신문",
            "smarttoday.co.kr": "스마트투데이", "newswhoplus.com": "뉴스후플러스",
            "mdtoday.co.kr": "메디컬투데이", "jeonmin.co.kr": "전민일보",
            "globalepic.co.kr": "글로벌이코노믹", "financialpost.co.kr": "파이낸셜포스트",
            "economytalk.kr": "이코노미톡뉴스", "delighti.co.kr": "딜라이트이슈",
            "ddaily.co.kr": "디지털데일리", "businessplus.kr": "비즈니스플러스", "bizwnews.com": "비즈월드뉴스",

            # 추가 언론사 (2025-12-22)
            "wemakenews.co.kr": "위메이크뉴스", "tournews21.com": "투어코리아", "siminilbo.co.kr": "시민일보",
            "public25.com": "퍼블릭타임스", "ngetnews.com": "뉴스저널리즘", "livesnews.com": "라이브뉴스",
            "lawleader.co.kr": "로리더", "koreaittimes.com": "코리아IT타임즈", "kmaeil.com": "경인매일",
            "incheonilbo.com": "인천일보", "ggilbo.com": "금강일보", "dnews.co.kr": "대한경제",
            "discoverynews.kr": "디스커버리뉴스", "ccdailynews.com": "충청일보", "bzeronews.com": "불교공뉴스",
            # 추가 언론사 (2026-02-05)
            "tinnews.co.kr": "틴뉴스",

            # [2026-09-10] 대량 보강.
            #   실측: DB 600건 중 435건(72%)이 매체명 없이 나가고 있었다(미매핑 도메인 191종).
            #   서울경제·뉴시스·매일경제·한국경제처럼 빈도가 높은 매체가 통째로 빠져 있었고,
            #   그 결과 텔레그램 알림이 '[매체명] 제목'이 아니라 제목만 덩그러니 나갔다.
            "sedaily.com": "서울경제", "newsis.com": "뉴시스", "mk.co.kr": "매일경제",
            "hankyung.com": "한국경제", "mt.co.kr": "머니투데이", "joongang.co.kr": "중앙일보",
            "chosun.com": "조선일보", "hani.co.kr": "한겨레", "khan.co.kr": "경향신문",
            "seoul.co.kr": "서울신문", "hankookilbo.com": "한국일보", "kmib.co.kr": "국민일보",
            "imaeil.com": "매일신문", "naeil.com": "내일신문", "ytn.co.kr": "YTN",
            "yonhapnewstv.co.kr": "연합뉴스TV", "imbc.com": "MBC", "sbs.co.kr": "SBS",
            "jtbc.co.kr": "JTBC", "ichannela.com": "채널A", "wowtv.co.kr": "한국경제TV",
            "fnnews.com": "파이낸셜뉴스", "etnews.com": "전자신문", "inews24.com": "아이뉴스24",
            "businesspost.co.kr": "비즈니스포스트", "thebell.co.kr": "더벨", "ebn.co.kr": "EBN",
            "fntimes.com": "한국금융신문", "newsprime.co.kr": "프라임경제", "fetv.co.kr": "FETV",
            "dailian.co.kr": "데일리안", "newdaily.co.kr": "뉴데일리", "pressian.com": "프레시안",
            "ohmynews.com": "오마이뉴스", "kukinews.com": "쿠키뉴스", "sisajournal.com": "시사저널",
            "newstomato.com": "뉴스토마토", "gukjenews.com": "국제뉴스", "theguru.co.kr": "더구루",
            "g-enews.com": "글로벌이코노믹", "pinpointnews.co.kr": "핀포인트뉴스",
            "metroseoul.co.kr": "메트로신문", "m-i.kr": "매일일보", "newscj.com": "천지일보",
            "viva100.com": "브릿지경제", "bloter.net": "블로터", "betanews.net": "베타뉴스",
            "zdnet.co.kr": "ZDNet코리아", "moneys.co.kr": "머니S", "ilyo.co.kr": "일요신문",
            "mediatoday.co.kr": "미디어오늘", "topstarnews.net": "톱스타뉴스",
            "starnewskorea.com": "스타뉴스", "newsinside.kr": "뉴스인사이드",
            "wolyo.co.kr": "월요신문", "news2day.co.kr": "뉴스투데이",
            "todayenergy.kr": "투데이에너지", "energy-news.co.kr": "에너지신문",
            "greened.kr": "그린포스트코리아", "veritas-a.com": "베리타스알파",
            "kwnews.co.kr": "강원일보", "kyeonggi.com": "경기일보",
            "einfomax.co.kr": "연합인포맥스", "kotra.or.kr": "KOTRA 해외시장뉴스",
        }
        if base in base_map:
            return base_map[base]

        # ── 폴백: 알 수 없는 도메인도 빈 문자열로 두지 않는다 ──
        # [2026-09-10] 종전에는 미매핑이면 ""를 반환해 알림에 매체명이 통째로 빠졌다.
        #   매핑 목록은 아무리 채워도 새 매체가 계속 등장하므로(실측 191종), 최후에는
        #   도메인 라벨이라도 보여주는 편이 '[매체명] 제목' 형식을 지키는 데 낫다.
        #   예: pinpointnews.co.kr → pinpointnews / news.einfomax.co.kr → einfomax
        label = base.split(".")[0]
        return label if label else ""
    except Exception:
        return ""



def _hashtag(keyword: str) -> str:
    """키워드를 텔레그램 해시태그로 변환. '[속보]' → '#속보'.

    [2026-09-10] 대괄호·공백 등 기호를 제거한다. 종전에는 keyword.replace(" ", "")만 해서
    '#[속보]'가 만들어졌고, 텔레그램 Markdown 파서가 대괄호를 링크 문법으로 보고 지워준
    덕분에 우연히 '#속보'로 보였다. 파서에 기대지 않고 명시적으로 정리한다.
    """
    return re.sub(r"[^0-9A-Za-z가-힣_]", "", keyword or "")


def format_news_message(title: str, press: str, date: str, link: str,
                        keyword: str, sentiment: str = "pos") -> str:
    """텔레그램 '새 뉴스' 알림 본문(HTML parse_mode 용)을 만든다.

    형식:
        🟢 <b>새 뉴스</b>
        #속보
        <b>[매체명]</b> 기사 제목
        🕐 날짜
        🔗 링크

    [2026-09-10] Markdown → HTML 로 교체.
      증상(실측): '[뉴스1] 속보용혜인 성평등부 장관...' 처럼 제목의 '[속보]'가 대괄호만
        사라지고 뒷단어에 붙어버렸다. 매체명이 없는 기사는 제목만 덩그러니 나갔다.
      원인: Markdown parse_mode에서 굵게(*...*) 밖의 '[속보]'는 미완성 링크로 해석돼
        대괄호가 삭제된다. 굵게 안('*[뉴스1]*')은 보존돼 형식이 들쭉날쭉해 보였다.
      대책: HTML parse_mode + html.escape 로 본문을 그대로 보존한다.
    """
    # 텔레그램 HTML 모드가 요구하는 건 < > & 뿐이다. quote=True로 두면 작은따옴표가
    # &#x27; 로 바뀌어 제목에 그대로 노출된다(실측). 따옴표는 이스케이프하지 않는다.
    def esc(v):
        return escape(str(v), quote=False)

    emoji = "🔴" if sentiment == "neg" else "🟢"
    lines = [f"{emoji} <b>새 뉴스</b>", ""]

    tag = _hashtag(keyword)
    if tag:
        lines.append(f"#{tag}")

    safe_title = esc(str(title or "").strip())
    if press:
        lines.append(f"<b>[{esc(press)}]</b> {safe_title}")
    else:
        lines.append(f"<b>{safe_title}</b>")

    if date:
        lines.append(f"🕐 {esc(date)}")
    if link:
        lines.append(f"🔗 {esc(link)}")
    return "\n".join(lines)


# ======================== 감성 분석 함수 ========================

# 감성 분석 캐시 (URL 기반)
_sentiment_cache = {}

def analyze_sentiment_rule_based(title: str, summary: str) -> str:
    """
    규칙 기반 감성 분석 (1차)

    Args:
        title: 기사 제목
        summary: 기사 요약

    Returns:
        "pos" (긍정/중립), "neg" (부정), "unk" (애매함)
    """
    text = f"{title}\n{summary}".lower()

    # 부정 키워드 (카톡 보고에서 '즉보/위기'로 다뤄진 패턴 보강)
    negative_keywords = [
        "의혹", "논란", "수사", "고발", "제재", "사고", "폭발", "중단", "실패",
        "적자", "급락", "불법", "배임", "횡령", "담합", "위반", "처벌", "파산",
        "해고", "감축", "적발", "기소", "벌금", "손실", "하락", "취소", "철회",
        "문제", "우려", "비판", "반발", "갈등", "충돌", "부실", "지연",
        # ── 안전·재해 (최고 위기) ──
        "사망", "중대재해", "붕괴", "추락", "화재", "부상", "재해",
        # ── 수사·규제·제재 ──
        "압수수색", "영업정지", "과징금", "구속", "현장조사", "행정처분", "리콜",
        # ── 노사 ──
        "파업", "쟁의", "점거", "직고용", "노사갈등",
        # ── 재무·신용 ──
        "디폴트", "부도", "회생", "워크아웃", "강등", "기한이익상실", "EOD",
        # ── 평판·기타 ──
        "소송", "결함", "리스크", "늑장", "불성실공시", "오염"
    ]

    # 긍정 키워드 (최소 세트)
    positive_keywords = [
        "협력", "확대", "투자", "수주", "계약", "진출", "성과", "개선", "상승",
        "혁신", "출시", "수상", "선정", "채택", "증가", "성장", "달성", "수익",
        "개발", "획득", "체결", "증설", "확보", "기여", "창출", "도입", "강화"
    ]

    # 키워드 카운트
    neg_count = sum(1 for kw in negative_keywords if kw in text)
    pos_count = sum(1 for kw in positive_keywords if kw in text)

    # 판정 로직
    if neg_count >= 2:
        return "neg"
    elif neg_count == 1 and pos_count == 0:
        return "neg"
    elif pos_count >= 1 and neg_count == 0:
        return "pos"
    elif pos_count > neg_count:
        return "pos"
    elif neg_count > pos_count:
        return "neg"
    else:
        return "unk"


def analyze_sentiment_llm(title: str, summary: str) -> str:
    """
    LLM 기반 감성 분석 (2차 보정 - unk만)

    Args:
        title: 기사 제목
        summary: 기사 요약

    Returns:
        "pos" (긍정/중립) or "neg" (부정)
    """
    try:
        # OpenAI API 키 확인
        api_key = os.getenv("OPENAI_API_KEY", "")
        if not api_key:
            return "unk"

        # 포스코인터내셔널 관점의 감성 분석 프롬프트
        prompt = f"""당신은 포스코인터내셔널의 홍보/IR 담당자입니다.
아래 뉴스 기사가 포스코인터내셔널 또는 포스코그룹의 기업 이미지, 평판, 주가에
긍정적인지 부정적인지 판단해주세요.

판단 기준:
- 긍정: 실적 호조, 수주/계약, 신사업 진출, 수상/인정, 협력 체결, 성장 소식
- 부정: 사고/재해, 수사/고발/제재, 실적 악화, 환경/노동 이슈, 소송, 논란/의혹
- 중립적인 인사이동, 단순 행사 보도 등은 긍정으로 분류

제목: {title}
요약: {summary}

답변은 반드시 "긍정" 또는 "부정" 중 하나만 출력하세요."""

        import requests
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json"
        }
        payload = {
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
            "max_tokens": 10
        }

        response = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers=headers,
            json=payload,
            timeout=10
        )

        if response.status_code == 200:
            result = response.json()
            answer = result["choices"][0]["message"]["content"].strip().lower()

            if "부정" in answer or "negative" in answer:
                return "neg"
            elif "긍정" in answer or "positive" in answer:
                return "pos"

        return "unk"

    except Exception as e:
        print(f"[DEBUG] LLM 감성 분석 오류: {e}")
        return "unk"


def get_article_sentiment(title: str, summary: str, url: str = "") -> str:
    """
    기사 감성 분석 (캐싱 + 2단계 분석)

    Args:
        title: 기사 제목
        summary: 기사 요약
        url: 기사 URL (캐싱 키)

    Returns:
        "pos" (긍정/중립) or "neg" (부정)
    """
    # 캐시 확인
    cache_key = url if url else f"{title}|{summary}"
    if cache_key in _sentiment_cache:
        return _sentiment_cache[cache_key]

    # 1차: 규칙 기반 (명확한 경우 즉시 반환)
    sentiment = analyze_sentiment_rule_based(title, summary)

    # 2차: 애매한 경우(unk) → OpenAI LLM 호출
    if sentiment == "unk":
        sentiment = analyze_sentiment_llm(title, summary)

    # LLM도 판단 못하면 기본값 pos
    if sentiment == "unk":
        sentiment = "pos"

    # 캐시 저장
    _sentiment_cache[cache_key] = sentiment

    return sentiment


# ======================== 네이버 API 함수 ========================

def fetch_naver_news(query: str, start: int = 1, display: int = 50, sort: str = "date"):
    """Naver 뉴스 API 호출 (연결 누수 방지)"""
    r = None
    try:
        url = "https://openapi.naver.com/v1/search/news.json"
        params = {"query": query, "start": start, "display": display, "sort": sort}
        headers = _naver_headers()

        if not headers.get("X-Naver-Client-Id") or not headers.get("X-Naver-Client-Secret"):
            return {"items": [], "error": "missing_keys"}

        r = requests.get(url, headers=headers, params=params, timeout=10)

        # API 할당량 초과 처리
        if r.status_code == 429:
            error_data = r.json() if r.text else {}
            error_msg = error_data.get("errorMessage", "API quota exceeded")
            print(f"[ERROR] API 할당량 초과 (429): {error_msg}")
            return {"items": [], "error": "quota_exceeded", "error_message": error_msg}

        r.raise_for_status()
        return r.json()

    except requests.exceptions.Timeout:
        print(f"[WARNING] Naver API timeout for query: {query}")
        return {"items": [], "error": "timeout"}
    except requests.exceptions.RequestException as e:
        print(f"[WARNING] Naver API request failed for query: {query}, error: {e}")
        if hasattr(e, 'response') and e.response is not None and e.response.status_code == 429:
            return {"items": [], "error": "quota_exceeded"}
        return {"items": [], "error": "request_failed"}
    except Exception as e:
        print(f"[WARNING] Unexpected error in fetch_naver_news: {e}")
        return {"items": [], "error": "unexpected"}
    finally:
        # 연결 누수 방지: 응답 객체 명시적으로 닫기
        if r is not None:
            r.close()


def crawl_naver_news(query: str, max_items: int = 200, sort: str = "date") -> pd.DataFrame:
    """Naver 뉴스 수집"""
    items, start, total = [], 1, 0
    display = min(50, max_items)
    max_attempts = 2
    attempt_count = 0
    quota_exceeded = False

    while total < max_items and start <= 100 and attempt_count < max_attempts:
        attempt_count += 1

        try:
            data = fetch_naver_news(query, start=start, display=min(display, max_items - total), sort=sort)

            # API 할당량 초과 체크
            if data.get("error") == "quota_exceeded":
                print(f"[ERROR] API 할당량 초과 감지 - 뉴스 수집 중단")
                quota_exceeded = True
                break

            arr = data.get("items", [])
            if not arr:
                break

            for it in arr:
                title = _clean_text(it.get("title"))
                desc = _clean_text(it.get("description"))
                link = it.get("originallink") or it.get("link") or ""
                pub = it.get("pubDate", "")
                try:
                    # GMT → KST 변환 후 tz 제거
                    dt = pd.to_datetime(pub, utc=True).tz_convert("Asia/Seoul").tz_localize(None)
                    date_str = dt.strftime("%Y-%m-%d %H:%M")
                except Exception:
                    date_str = ""

                # 감성 분석 추가
                sentiment = get_article_sentiment(title, desc, link)

                items.append({
                    "날짜": date_str,
                    "매체명": _publisher_from_link(link),
                    "검색키워드": query,
                    "기사제목": title,
                    "주요기사 요약": desc,
                    "URL": link,
                    "sentiment": sentiment
                })

            got = len(arr)
            total += got
            if got == 0:
                break
            start += got

        except Exception as e:
            print(f"[WARNING] Error in crawl_naver_news attempt {attempt_count}: {e}")
            break

    df = pd.DataFrame(items, columns=["날짜", "매체명", "검색키워드", "기사제목", "주요기사 요약", "URL", "sentiment"])

    # API 할당량 초과 정보 저장
    if quota_exceeded:
        df.attrs['quota_exceeded'] = True

    if not df.empty:
        # 최신순 정렬
        df["날짜_datetime"] = pd.to_datetime(df["날짜"], errors="coerce")
        df = df.sort_values("날짜_datetime", ascending=False, na_position="last").reset_index(drop=True)
        df = df.drop("날짜_datetime", axis=1)

        # 중복 제거
        key = df["URL"].where(df["URL"].astype(bool), df["기사제목"] + "|" + df["날짜"])
        df = df.loc[~key.duplicated()].reset_index(drop=True)
    return df


def crawl_google_news_rss(query: str = "POSCO International", max_items: int = 50) -> pd.DataFrame:
    """
    Google News RSS 기반 뉴스 수집 (미국 + 한국 지역)

    Args:
        query: 검색 쿼리 (기본값: "POSCO International" 정확 검색)
        max_items: 최대 수집 개수 (지역별)

    Returns:
        DataFrame with columns: 날짜, 매체명, 검색키워드, 기사제목, 주요기사 요약, URL, sentiment
    """
    items = []
    seen_urls = set()  # URL 중복 방지

    # 다중 지역 설정: 미국(글로벌) + 한국(로컬 언론사 커버)
    regions = [
        ("en-US", "US", "US:en"),   # 미국/글로벌
        ("ko", "KR", "KR:ko"),       # 한국
    ]

    try:
        encoded_query = urllib.parse.quote(f'"{query}"')

        for hl, gl, ceid in regions:
            rss_url = f"https://news.google.com/rss/search?q={encoded_query}&hl={hl}&gl={gl}&ceid={ceid}"
            print(f"[DEBUG] Fetching Google News RSS ({gl}): {rss_url}")

            try:
                # RSS 피드 가져오기
                response = requests.get(rss_url, timeout=10, headers={
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
                })
                response.raise_for_status()

                # XML 파싱
                root = ET.fromstring(response.content)

                # RSS 2.0 형식: channel/item
                channel = root.find('channel')
                if channel is None:
                    print(f"[WARNING] No channel found in RSS feed ({gl})")
                    continue

                rss_items = channel.findall('item')[:max_items]
                print(f"[DEBUG] Found {len(rss_items)} items in RSS feed ({gl})")

                for item in rss_items:
                    try:
                        title_elem = item.find('title')
                        link_elem = item.find('link')
                        pub_date_elem = item.find('pubDate')
                        desc_elem = item.find('description')

                        if title_elem is None or link_elem is None:
                            continue

                        title = _clean_text(title_elem.text or "")
                        link = link_elem.text or ""
                        pub_date = pub_date_elem.text or "" if pub_date_elem is not None else ""
                        description = _clean_text(desc_elem.text or "") if desc_elem is not None else ""

                        # URL 중복 체크 (지역 간 중복 방지)
                        normalized_link = _normalize_url(link)
                        if normalized_link in seen_urls:
                            continue
                        seen_urls.add(normalized_link)

                        # 1차 필터: 제목 또는 요약에 "POSCO International" 포함 확인 (대소문자 무시)
                        title_lower = title.lower()
                        desc_lower = description.lower()
                        target_phrase = "posco international"

                        if target_phrase not in title_lower and target_phrase not in desc_lower:
                            # 제목/요약에 없으면 skip (본문 크롤링 제거 - 성능 병목)
                            print(f"[DEBUG] Filtered out (no match in title/desc): {title[:50]}")
                            continue

                        # 날짜 파싱 (RFC 822 형식)
                        date_str = ""
                        if pub_date:
                            try:
                                from email.utils import parsedate_to_datetime
                                dt = parsedate_to_datetime(pub_date)
                                # KST로 변환
                                dt_kst = dt.astimezone(timezone(timedelta(hours=9)))
                                date_str = dt_kst.strftime("%Y-%m-%d %H:%M")
                            except Exception as date_err:
                                print(f"[DEBUG] Date parsing failed: {pub_date} ({date_err})")
                                date_str = ""

                        # 매체명 추출
                        publisher = _publisher_from_link(link)

                        # 감성 분석
                        sentiment = get_article_sentiment(title, description, link)

                        items.append({
                            "날짜": date_str,
                            "매체명": publisher,
                            "검색키워드": query,
                            "기사제목": title,
                            "주요기사 요약": description,
                            "URL": link,
                            "sentiment": sentiment
                        })

                    except Exception as item_err:
                        print(f"[WARNING] Error processing RSS item: {item_err}")
                        continue

            except Exception as region_err:
                print(f"[WARNING] Error fetching RSS for region {gl}: {region_err}")
                continue

        print(f"[DEBUG] Google News RSS collected {len(items)} items after filtering (US+KR)")

    except Exception as e:
        print(f"[WARNING] Error in crawl_google_news_rss: {e}")
        return pd.DataFrame(columns=["날짜", "매체명", "검색키워드", "기사제목", "주요기사 요약", "URL", "sentiment"])

    # DataFrame 생성
    df = pd.DataFrame(items, columns=["날짜", "매체명", "검색키워드", "기사제목", "주요기사 요약", "URL", "sentiment"])

    if not df.empty:
        # 최신순 정렬
        df["날짜_datetime"] = pd.to_datetime(df["날짜"], errors="coerce")
        df = df.sort_values("날짜_datetime", ascending=False, na_position="last").reset_index(drop=True)
        df = df.drop("날짜_datetime", axis=1)

        # URL 중복 제거
        df = df.drop_duplicates(subset=["URL"], keep="first").reset_index(drop=True)

    return df


def merge_news_sources(naver_df: pd.DataFrame, google_df: pd.DataFrame) -> pd.DataFrame:
    """
    Naver와 Google News RSS 결과를 병합하고 중복 제거

    Args:
        naver_df: Naver 뉴스 수집 결과
        google_df: Google News RSS 수집 결과

    Returns:
        병합된 DataFrame (URL 기준 dedupe, 최신순 정렬)
    """
    # 둘 다 비어있으면 빈 DataFrame 반환
    if naver_df.empty and google_df.empty:
        return pd.DataFrame(columns=["날짜", "매체명", "검색키워드", "기사제목", "주요기사 요약", "URL", "sentiment"])

    # 하나만 있으면 그것을 반환
    if naver_df.empty:
        return google_df.copy()
    if google_df.empty:
        return naver_df.copy()

    # 둘 다 있으면 병합
    merged = pd.concat([naver_df, google_df], ignore_index=True)

    # URL 기준 중복 제거 (먼저 나온 것 유지)
    merged = merged.drop_duplicates(subset=["URL"], keep="first").reset_index(drop=True)

    # 최신순 정렬
    if not merged.empty:
        merged["날짜_datetime"] = pd.to_datetime(merged["날짜"], errors="coerce")
        merged = merged.sort_values("날짜_datetime", ascending=False, na_position="last").reset_index(drop=True)
        merged = merged.drop("날짜_datetime", axis=1)

    return merged


# ======================== DB 함수 ========================

def load_news_db() -> pd.DataFrame:
    """뉴스 DB 로드"""
    if os.path.exists(NEWS_DB_FILE):
        try:
            df = pd.read_csv(NEWS_DB_FILE, encoding="utf-8")
            # 기존 데이터에 sentiment 컬럼이 없으면 추가
            if "sentiment" not in df.columns:
                df["sentiment"] = "pos"  # 기본값: 긍정/중립
            return df
        except Exception as e:
            print(f"[WARNING] DB 로드 실패: {e}")
    return pd.DataFrame(columns=["날짜","매체명","검색키워드","기사제목","주요기사 요약","URL","sentiment"])


def save_news_db(df: pd.DataFrame):
    """뉴스 DB 저장"""
    if df.empty:
        print("[DEBUG] save_news_db skipped: empty dataframe")
        return

    # 매체명 정리 (URL 기반)
    if "매체명" in df.columns and "URL" in df.columns:
        for idx, row in df.iterrows():
            if pd.notna(row["URL"]):
                df.at[idx, "매체명"] = _publisher_from_link(row["URL"])

    # ── 저장 상한 ──
    # [2026-09-04] 단순 head(200) → '키워드별 상한 + 전체 상한'으로 변경.
    #   경위: 담당자가 '[속보]'·'[단독]'을 등록하자(업무상 필요) 해당 태그가 시간당 약 145건씩
    #     유입돼 200행을 약 83분이면 가득 채웠다. 그 전까지 200행은 약 22시간을 담았는데,
    #     유입량이 큰 한 키워드가 나머지 전부를 밀어내 포스코 기사가 당일치도 남지 않게 된다.
    #   대책: 키워드마다 최신 MAX_ROWS_PER_KEYWORD건까지만 보관해 한 키워드의 점유를 묶고,
    #     그 뒤 전체를 MAX_DB_ROWS로 자른다. 유입량이 적은 키워드의 기사는 오래 남고,
    #     유입량이 많은 키워드도 최신분은 항상 보인다.
    out = df.copy()
    if "검색키워드" in out.columns and "날짜" in out.columns:
        out = out.sort_values("날짜", ascending=False, na_position="last")
        out = out.groupby("검색키워드", sort=False, group_keys=False).head(MAX_ROWS_PER_KEYWORD)
        out = out.sort_values("날짜", ascending=False, na_position="last").reset_index(drop=True)
    out = out.head(MAX_DB_ROWS).copy()

    # data 폴더 생성
    os.makedirs(DATA_FOLDER, exist_ok=True)

    out.to_csv(NEWS_DB_FILE, index=False, encoding="utf-8")
    print(f"[DEBUG] news saved: {len(out)} rows -> {NEWS_DB_FILE}")


# ======================== 캐시 함수 ========================

def load_sent_cache() -> set:
    """전송된 기사 캐시를 파일에서 로드 (TTL 적용)"""
    if os.path.exists(SENT_CACHE_FILE):
        try:
            with open(SENT_CACHE_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)

                # TTL 지원 여부 확인
                if "url_timestamps" in data:
                    # TTL 기반 캐시 (타임스탬프 포함)
                    from datetime import timedelta
                    url_timestamps = data.get("url_timestamps", {})
                    ttl_days = data.get("ttl_days", 7)
                    now = datetime.now()
                    cutoff_time = now - timedelta(days=ttl_days)

                    # 유효한 URL만 로드
                    valid_urls = set()
                    expired_count = 0
                    for url, timestamp_str in url_timestamps.items():
                        try:
                            timestamp = datetime.fromisoformat(timestamp_str)
                            if timestamp > cutoff_time:
                                valid_urls.add(url)
                            else:
                                expired_count += 1
                        except Exception:
                            # 타임스탬프 파싱 실패 시 포함 (안전 장치)
                            valid_urls.add(url)

                    if expired_count > 0:
                        print(f"[DEBUG] TTL 만료 URL 제거: {expired_count}건")

                    print(f"[DEBUG] 전송 캐시 로드 완료: {len(valid_urls)}건 (TTL: {ttl_days}일)")
                    return valid_urls
                else:
                    # 레거시 캐시 (타임스탬프 없음)
                    cache = set(data.get("urls", []))
                    print(f"[DEBUG] 전송 캐시 로드 완료 (레거시): {len(cache)}건")
                    return cache

        except Exception as e:
            print(f"[WARNING] 전송 캐시 로드 실패: {e}")
            return set()
    else:
        print(f"[DEBUG] 전송 캐시 파일 없음 - 새로 생성")
        return set()


def save_sent_cache(cache: set, ttl_days: int = 7):
    """
    전송된 기사 캐시를 파일에 저장 (TTL 기반, 원자적 쓰기)

    Args:
        cache: 저장할 URL 캐시
        ttl_days: TTL (Time To Live) 일수 (기본: 7일)
    """
    try:
        from datetime import timedelta
        import tempfile
        os.makedirs(DATA_FOLDER, exist_ok=True)

        # 기존 캐시 로드 (타임스탬프 유지)
        existing_timestamps = {}
        if os.path.exists(SENT_CACHE_FILE):
            try:
                with open(SENT_CACHE_FILE, 'r', encoding='utf-8') as f:
                    existing_data = json.load(f)
                    existing_timestamps = existing_data.get("url_timestamps", {})
            except Exception:
                pass

        # 현재 시간
        now = datetime.now()
        cutoff_time = now - timedelta(days=ttl_days)

        # URL 타임스탬프 업데이트
        url_timestamps = {}
        for url in cache:
            if url in existing_timestamps:
                # 기존 타임스탬프 유지
                try:
                    timestamp = datetime.fromisoformat(existing_timestamps[url])
                    if timestamp > cutoff_time:
                        url_timestamps[url] = existing_timestamps[url]
                    else:
                        # 만료된 경우 현재 시간으로 갱신
                        url_timestamps[url] = now.isoformat()
                except Exception:
                    url_timestamps[url] = now.isoformat()
            else:
                # 신규 URL은 현재 시간
                url_timestamps[url] = now.isoformat()

        # 최신 MAX_SENT_CACHE개만 유지 (타임스탬프 기준)
        if len(url_timestamps) > MAX_SENT_CACHE:
            sorted_urls = sorted(url_timestamps.items(), key=lambda x: x[1], reverse=True)
            url_timestamps = dict(sorted_urls[:MAX_SENT_CACHE])

        data = {
            "url_timestamps": url_timestamps,
            "urls": list(url_timestamps.keys()),  # 하위 호환성
            "last_updated": now.strftime("%Y-%m-%d %H:%M:%S"),
            "count": len(url_timestamps),
            "ttl_days": ttl_days
        }

        # 원자적 쓰기 (임시 파일 + rename)
        # 동시 쓰기 시에도 파일 손상 방지
        temp_fd, temp_path = tempfile.mkstemp(dir=DATA_FOLDER, suffix='.tmp')
        try:
            # os.fdopen이 temp_fd를 인수받으므로, 이후 temp_fd는 자동으로 관리됨
            with os.fdopen(temp_fd, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)

            # Windows에서는 기존 파일 삭제 필요
            if os.path.exists(SENT_CACHE_FILE):
                try:
                    os.remove(SENT_CACHE_FILE)
                except Exception:
                    pass

            # 임시 파일을 최종 파일로 이동 (원자적 연산)
            os.replace(temp_path, SENT_CACHE_FILE)

            print(f"[DEBUG] 전송 캐시 저장 완료: {len(url_timestamps)}건 (TTL: {ttl_days}일) -> {SENT_CACHE_FILE}")
        except Exception as e:
            # 임시 파일 정리 - 파일이 이미 닫혔을 수 있으므로 조심스럽게 처리
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except Exception:
                pass
            raise e
    except Exception as e:
        print(f"[WARNING] 전송 캐시 저장 실패: {e}")


# ======================== Pending 큐 관리 ========================

def _generate_article_hash(title: str, date: str) -> str:
    """
    기사 해시 ID 생성 (URL 외 보조 식별자)
    - title + date 조합으로 해시 생성
    - 같은 기사가 다른 URL로 올 경우 대응
    """
    import hashlib
    try:
        combined = f"{title}|{date}".strip()
        return hashlib.md5(combined.encode('utf-8')).hexdigest()[:16]
    except Exception:
        return ""


def load_pending_queue() -> dict:
    """
    Pending 큐 로드 (TTL 적용)

    Returns:
        dict: {url: {title, link, date, press, keyword, sentiment, retry_count, last_attempt, hash_id}}
    """
    if os.path.exists(PENDING_QUEUE_FILE):
        try:
            with open(PENDING_QUEUE_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)

                pending_queue = data.get("queue", {})
                now = datetime.now()

                # TTL 적용: 오래된 기사 제거
                valid_queue = {}
                expired_count = 0
                for url, article in pending_queue.items():
                    try:
                        last_attempt = datetime.fromisoformat(article.get("last_attempt", ""))
                        hours_diff = (now - last_attempt).total_seconds() / 3600

                        if hours_diff <= PENDING_TTL_HOURS:
                            valid_queue[url] = article
                        else:
                            expired_count += 1
                    except Exception:
                        # 파싱 실패 시 포함 (안전 장치)
                        valid_queue[url] = article

                if expired_count > 0:
                    print(f"[DEBUG] Pending 큐 TTL 만료: {expired_count}건 제거")

                print(f"[DEBUG] Pending 큐 로드: {len(valid_queue)}건 (TTL: {PENDING_TTL_HOURS}시간)")
                return valid_queue

        except Exception as e:
            print(f"[WARNING] Pending 큐 로드 실패: {e}")
            return {}
    else:
        print(f"[DEBUG] Pending 큐 파일 없음 - 새로 생성")
        return {}


def save_pending_queue(queue: dict):
    """
    Pending 큐 저장 (원자적 쓰기)

    Args:
        queue: {url: {title, link, date, press, keyword, sentiment, retry_count, last_attempt, hash_id}}
    """
    try:
        import tempfile
        os.makedirs(DATA_FOLDER, exist_ok=True)

        data = {
            "queue": queue,
            "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "count": len(queue)
        }

        # 원자적 쓰기 (임시 파일 + rename)
        temp_fd, temp_path = tempfile.mkstemp(dir=DATA_FOLDER, suffix='.tmp')
        try:
            # os.fdopen이 temp_fd를 인수받으므로, 이후 temp_fd는 자동으로 관리됨
            with os.fdopen(temp_fd, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)

            # Windows에서는 기존 파일 삭제 필요
            if os.path.exists(PENDING_QUEUE_FILE):
                try:
                    os.remove(PENDING_QUEUE_FILE)
                except Exception:
                    pass

            os.replace(temp_path, PENDING_QUEUE_FILE)
            print(f"[DEBUG] Pending 큐 저장 완료: {len(queue)}건 -> {PENDING_QUEUE_FILE}")
        except Exception as e:
            # 임시 파일 정리 - 파일이 이미 닫혔을 수 있으므로 조심스럽게 처리
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except Exception:
                pass
            raise e
    except Exception as e:
        print(f"[WARNING] Pending 큐 저장 실패: {e}")


def add_to_pending(article: dict, pending_queue: dict) -> dict:
    """
    Pending 큐에 기사 추가

    Args:
        article: {title, link, date, press, keyword, sentiment}
        pending_queue: 현재 pending 큐

    Returns:
        dict: 업데이트된 pending 큐
    """
    try:
        url = article.get("link", "")
        if not url:
            return pending_queue

        # 이미 pending에 있으면 스킵
        if url in pending_queue:
            return pending_queue

        # 해시 ID 생성
        hash_id = _generate_article_hash(article.get("title", ""), article.get("date", ""))

        pending_queue[url] = {
            "title": article.get("title", ""),
            "link": url,
            "date": article.get("date", ""),
            "press": article.get("press", ""),
            "keyword": article.get("keyword", ""),
            "sentiment": article.get("sentiment", "pos"),
            "retry_count": 0,
            "last_attempt": datetime.now().isoformat(),
            "hash_id": hash_id
        }

        print(f"[DEBUG] Pending 큐 추가: {article.get('title', '')[:50]}...")
        return pending_queue

    except Exception as e:
        print(f"[WARNING] Pending 큐 추가 실패: {e}")
        return pending_queue


def remove_from_pending(url: str, pending_queue: dict) -> dict:
    """
    Pending 큐에서 기사 제거

    Args:
        url: 제거할 기사 URL
        pending_queue: 현재 pending 큐

    Returns:
        dict: 업데이트된 pending 큐
    """
    try:
        if url in pending_queue:
            title = pending_queue[url].get("title", "")
            del pending_queue[url]
            print(f"[DEBUG] Pending 큐 제거: {title[:50]}...")
        return pending_queue
    except Exception as e:
        print(f"[WARNING] Pending 큐 제거 실패: {e}")
        return pending_queue


# ======================== API 할당량 관리 ========================

def _quota_day() -> str:
    """할당량 카운터의 '오늘' 날짜 (한국시간 기준).

    서버는 UTC로 도는데 과거엔 datetime.now()(UTC)로 날짜를 판정해 카운터가
    UTC 자정(=한국 오전 9시)에 리셋됐다. 네이버 API 실제 할당량은 한국 자정(00:00 KST)에
    리셋되므로, 이를 일치시켜 리셋 시점 혼선과 잔여량 오차를 없앤다.
    """
    return datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")


def _load_api_usage_data() -> dict:
    """api_usage.json 전체 로드 (오늘 날짜만 유효, 아니면 초기화)."""
    today = _quota_day()
    if os.path.exists(API_USAGE_FILE):
        try:
            with open(API_USAGE_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if data.get("date") == today:
                return data
        except Exception as e:
            print(f"[WARNING] API 사용량 로드 실패: {e}")
    return {"date": today, "count": 0, "alerts_sent": []}


def load_api_usage() -> int:
    """오늘 API 사용량(호출 수) 로드"""
    return _load_api_usage_data().get("count", 0)


def _write_api_usage(count: int, alerts_sent: list):
    """api_usage.json 기록 (count + 당일 경고 발송 플래그 alerts_sent 보존)."""
    os.makedirs(DATA_FOLDER, exist_ok=True)
    today = _quota_day()
    data = {
        "date": today,
        "count": count,
        "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "quota_remaining": MAX_API_CALLS_PER_DAY - count,
        "quota_percentage": (count / MAX_API_CALLS_PER_DAY) * 100,
        "alerts_sent": alerts_sent,  # 당일 이미 보낸 임계값 라벨(["80","95"]) — 중복 알림 방지
    }
    with open(API_USAGE_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def save_api_usage(count: int):
    """오늘 API 사용량 저장 (당일 경고 발송 플래그는 보존)"""
    try:
        existing = _load_api_usage_data()
        alerts_sent = existing.get("alerts_sent", [])
        _write_api_usage(count, alerts_sent)
        pct = (count / MAX_API_CALLS_PER_DAY) * 100
        print(f"[DEBUG] API 사용량 저장: {count}/{MAX_API_CALLS_PER_DAY} ({pct:.1f}%)")
    except Exception as e:
        print(f"[WARNING] API 사용량 저장 실패: {e}")


def increment_api_usage(calls: int = 1) -> int:
    """API 사용량 증가 및 현재 사용량 반환"""
    current = load_api_usage()
    new_count = current + calls
    save_api_usage(new_count)
    return new_count


def check_api_quota(required_calls: int = 1) -> bool:
    """
    API 할당량 확인

    Args:
        required_calls: 필요한 API 호출 횟수

    Returns:
        True: 할당량 여유 있음, False: 할당량 부족
    """
    current = load_api_usage()
    remaining = MAX_API_CALLS_PER_DAY - current

    if remaining < required_calls:
        print(f"[WARNING] ⚠️ API 할당량 부족: 남은 호출 {remaining}회, 필요 {required_calls}회")
        return False

    if current >= API_QUOTA_WARNING_THRESHOLD:
        print(f"[WARNING] ⚠️ API 할당량 80% 도달: {current}/{MAX_API_CALLS_PER_DAY} ({(current/MAX_API_CALLS_PER_DAY)*100:.1f}%)")

    return True


# ======================== 초기화 상태 관리 ========================

def is_first_run() -> bool:
    """첫 실행 여부 확인 (상태 파일 기준)"""
    if not os.path.exists(STATE_FILE):
        return True

    try:
        with open(STATE_FILE, 'r', encoding='utf-8') as f:
            state = json.load(f)
            return not state.get("initialized", False)
    except Exception as e:
        print(f"[WARNING] 상태 파일 로드 실패: {e}")
        return True


def mark_initialized():
    """초기화 완료 표시"""
    try:
        os.makedirs(DATA_FOLDER, exist_ok=True)
        state = {
            "initialized": True,
            "first_run_date": datetime.now().isoformat(),
            "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }
        with open(STATE_FILE, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        print(f"[DEBUG] 시스템 초기화 완료 표시")
    except Exception as e:
        print(f"[WARNING] 상태 파일 저장 실패: {e}")


# ======================== 신규 기사 감지 ========================

def detect_new_articles(old_df: pd.DataFrame, new_df: pd.DataFrame, sent_cache: set, pending_queue: dict = None) -> list:
    """
    기존 DB와 새로운 데이터를 비교하여 신규 기사 감지
    - URL을 우선 식별자로 사용
    - 캐시와 DB 중복 체크
    """
    try:
        # 첫 실행 체크 (상태 파일 기준)
        if is_first_run():
            print(f"[DEBUG] 첫 실행 감지 - 알림 스킵하고 초기화")
            mark_initialized()
            return []

        # DB가 비어있지만 첫 실행이 아니면 경고 (데이터 손실 가능성)
        if old_df.empty and not is_first_run():
            print(f"[WARNING] ⚠️ DB가 비어있지만 첫 실행이 아님 - 데이터 손실 가능성")
            # 이 경우에도 신규 기사로 처리 (복구 목적)

        if new_df.empty:
            return []

        # 현재 시간 기준 (KST)
        KST = timezone(timedelta(hours=9))
        now = datetime.now(KST).replace(tzinfo=None)  # KST 시간을 naive datetime으로

        # 기존 DB의 URL + 해시 ID 세트 생성 (강화된 중복 체크)
        old_urls = set()
        old_urls_normalized = set()
        old_hash_ids = set()  # 해시 ID 기반 중복 체크

        for _, row in old_df.iterrows():
            url = str(row.get("URL", "")).strip()
            if url and url != "nan" and url != "":
                old_urls.add(url)
                old_urls_normalized.add(_normalize_url(url))

                # 해시 ID 생성 및 수집
                title = str(row.get("기사제목", "")).strip()
                date = str(row.get("날짜", "")).strip()
                hash_id = _generate_article_hash(title, date)
                if hash_id:
                    old_hash_ids.add(hash_id)

        print(f"[DEBUG] 기존 DB URL 수: {len(old_urls)} (정규화: {len(old_urls_normalized)})")
        print(f"[DEBUG] 기존 DB 해시 ID 수: {len(old_hash_ids)}건")
        print(f"[DEBUG] 캐시 크기: {len(sent_cache)}건")
        print(f"[DEBUG] 수집된 신규 데이터 수: {len(new_df)}")

        # 신규 기사 감지 (시간 필터링 추가)
        new_articles = []
        MAX_ARTICLE_AGE_HOURS = 2  # 발행 2시간 초과 기사 스킵 (캐시 유실 시 반복 발송 방지)

        for _, row in new_df.iterrows():
            url = str(row.get("URL", "")).strip()
            title = str(row.get("기사제목", "")).strip()
            article_date_str = row.get("날짜", "")

            # URL이 없거나 비어있으면 스킵
            if not url or url == "nan" or url == "":
                continue

            # URL 정규화
            url_normalized = _normalize_url(url)

            # 해시 ID 생성 (보조 식별자)
            hash_id = _generate_article_hash(title, article_date_str)

            # 5단계 중복 체크: URL + 정규화 URL + 캐시 + 해시 ID + pending 큐
            is_in_db_url = url in old_urls or url_normalized in old_urls_normalized
            is_in_cache = url in sent_cache or url_normalized in sent_cache
            is_in_db_hash = hash_id in old_hash_ids if hash_id else False
            is_in_pending = bool(pending_queue) and (url in pending_queue or url_normalized in pending_queue)

            if is_in_db_url or is_in_cache or is_in_db_hash or is_in_pending:
                if is_in_db_hash and not is_in_db_url:
                    print(f"[DEBUG] 🔍 해시 ID 중복 감지 (다른 URL): {title[:50]}...")
                if is_in_pending:
                    print(f"[DEBUG] ⏭️ Pending 큐 중복 스킵: {title[:50]}...")
                continue

            # 신규 기사 - 날짜 필터링 (개선됨)
            article_date_str = row.get("날짜", "")
            should_notify = True  # 기본값: 신규 기사면 알림
            hours_diff = None

            try:
                article_date = pd.to_datetime(article_date_str, errors="coerce")
                if pd.notna(article_date):
                    time_diff = now - article_date
                    hours_diff = time_diff.total_seconds() / 3600

                    # 시간 기반 필터링: 최근 7일 이내만 알림
                    if hours_diff <= MAX_ARTICLE_AGE_HOURS:
                        print(f"[DEBUG] ✅ 신규 기사 감지: {title[:50]}... ({hours_diff:.1f}시간 전)")
                    else:
                        print(f"[DEBUG] ⏭️ 오래된 기사 스킵 ({hours_diff:.1f}시간 경과): {title[:50]}...")
                        continue  # 발행 2시간 초과 기사는 발송 스킵
                else:
                    # 날짜 파싱 실패 시에도 신규 기사로 처리 (개선!)
                    print(f"[DEBUG] ⚠️ 날짜 파싱 실패, 하지만 신규 기사로 알림: {title[:50]}... (날짜: {article_date_str})")
            except Exception as e:
                # 예외 발생 시에도 신규 기사로 처리 (개선!)
                print(f"[DEBUG] ⚠️ 날짜 처리 오류, 하지만 신규 기사로 알림: {title[:50]}... - {str(e)}")

            # 매체명과 키워드 추출
            press = _publisher_from_link(url)
            keyword = str(row.get("검색키워드", "")).strip()
            sentiment = str(row.get("sentiment", "pos")).strip()

            new_articles.append({
                "title": title if title and title != "nan" else "제목 없음",
                "link": url,
                "date": article_date_str,
                "press": press,
                "keyword": keyword,
                "sentiment": sentiment
            })

        print(f"[DEBUG] 총 {len(new_articles)}건의 신규 기사 감지 (DB+캐시 중복 제거)")
        return new_articles

    except Exception as e:
        print(f"[DEBUG] 신규 기사 감지 오류: {str(e)}")
        import traceback
        print(f"[DEBUG] 상세 오류:\n{traceback.format_exc()}")
        return []


# ======================== 텔레그램 알림 ========================

def merge_remote_sent_cache(sent_cache: set) -> set:
    """발송 직전, 원격(repo)에 커밋된 sent_cache를 병합해 다른 발송 주체의 최근 발송분을 반영.

    발송 주체가 여러 개(Streamlit 앱 auto_monitor, heartbeat 런 A/B(50분 루프 20분 겹침),
    news_monitor 백업 워크플로) 동시 가동되므로, 각자 프로세스 시작 시점 캐시만 믿으면
    다른 주체가 방금 보낸 기사를 '미발송'으로 판단해 중복 발송이 발생한다.
    발송 루프 직전에 원격 캐시를 병합해 이 창을 프로세스 수명(최대 50분) → 수 초로 줄인다.
    실패해도 기존 캐시로 진행 (기능 저하 없음, 중복 방지만 약화)."""
    try:
        repo = os.getenv("GH_REPO", "kimwoss/Risk_management")
        url = f"https://raw.githubusercontent.com/{repo}/{BOT_DATA_BRANCH}/data/sent_articles_cache.json?t={int(time.time())}"
        r = requests.get(url, timeout=8)
        if r.status_code == 200:
            data = r.json()
            remote_urls = data.get("url_timestamps", {}).keys() if "url_timestamps" in data else data.get("urls", [])
            before = len(sent_cache)
            for u in remote_urls:
                sent_cache.add(u)
            added = len(sent_cache) - before
            if added:
                print(f"[DEBUG] 원격 sent_cache 병합: +{added}건 (다른 발송 주체의 최근 발송분)")
    except Exception as e:
        print(f"[DEBUG] 원격 sent_cache 병합 실패(무시하고 진행): {e}")
    return sent_cache


_TITLE_LEAD_TAG = re.compile(r"^\s*(\[[^\]]{1,12}\]|\([^)]{1,12}\)|【[^】]{1,12}】|<[^>]{1,12}>)\s*")
_TITLE_ANY_TAG = re.compile(r"[\[\(【<][^\]\)】>]{1,12}[\]\)】>]")


def _title_key(title: str) -> str:
    """같은 사건 판별용 제목 정규화 — 태그·따옴표·기호·공백을 걷어낸다.

    [2026-09-11] 담당자 신고: "텔레그램 뉴스가 일부 시점에 다시 중복돼 온다."
      실측(루프 00:00~05:11Z): 전송 419건 중 같은 제목이 반복된 발송이 다수.
      그러나 같은 URL 재발송은 0건이었다. 전부 '다른 매체가 같은 사건을 보도한 기사'였다.
        예) '[속보] 검찰, 김병기 구속영장 보완수사 요구' — 고유 URL 24개, 매체 24곳
      기존 차단은 URL과 '제목|날짜' 완전일치 해시뿐이라, 따옴표(“ vs ")·띄어쓰기·
      분 단위 시각만 달라도 전부 통과했다. 게다가 1회 발송 상한(10건) 때문에 몰린 사본이
      여러 라운드에 나뉘어 흘러나가 "잠잠하다가 다시 중복"처럼 보였다.
    """
    t = unescape(title or "").rstrip(". …")
    while (m := _TITLE_LEAD_TAG.match(t)):
        t = t[m.end():]
    t = _TITLE_ANY_TAG.sub(" ", t)
    t = t.replace("檢", "검찰").replace("李", "이")
    return re.sub(r"[^0-9A-Za-z가-힣一-龥]", "", t).lower()


_TITLE_STOPWORDS = {
    "대통령", "오늘", "내일", "관련", "대한", "위해", "밝혀", "밝혔다", "나서", "예정",
    "계획", "전망", "재차", "속보", "단독", "종합",
}
# 매체마다 한자 약칭을 섞어 써서 같은 사건이 다르게 보인다(실측: '李대통령' vs '이 대통령').
_HANJA_MAP = {"李": "이", "尹": "윤", "朴": "박", "檢": "검찰", "靑": "청와대",
              "與": "여당", "野": "야당", "韓": "한국", "美": "미국", "中": "중국",
              "日": "일본", "北": "북한"}


def _title_words(title: str) -> set:
    """같은 사건 판별용 제목 단어 집합. 괄호 태그·기호·조사성 불용어를 걷어낸다."""
    t = unescape(title or "")
    for a, b in _HANJA_MAP.items():
        t = t.replace(a, b)
    t = re.sub(r"\[[^\]]{1,12}\]", " ", t)
    t = re.sub(r"[^0-9A-Za-z가-힣]", " ", t)
    return {w for w in t.split() if len(w) >= 2 and w not in _TITLE_STOPWORDS}


def _word_overlap(a: set, b: set) -> float:
    """두 단어 집합의 자카드 유사도."""
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def is_core_article(title: str) -> bool:
    """포스코를 직접 다룬 기사인가. 참이면 어떤 필터도 세게 걸지 않는다."""
    t = (title or "").upper()
    return "포스코" in t or "POSCO" in t


def is_irrelevant_category(title: str):
    """포스코인터내셔널 업무와 무관한 카테고리면 그 이름을, 아니면 None.

    면제어(CATEGORY_EXEMPT_TERMS)가 하나라도 걸리면 무조건 None을 돌려준다.
    """
    t = (title or "").upper()
    if any(w.upper() in t for w in CATEGORY_EXEMPT_TERMS):
        return None
    for cat, words in IRRELEVANT_CATEGORIES.items():
        if any(w.upper() in t for w in words):
            return cat
    return None


def load_sent_titles() -> dict:
    """최근 발송 제목 {key: {"ts": iso, "w": 단어집합}}. 창 밖은 버린다.

    옛 형식({key: iso문자열})도 읽는다 — 그 항목은 단어가 없어 글자 유사도로만 비교된다.
    """
    try:
        with open(SENT_TITLES_FILE, "r", encoding="utf-8") as f:
            titles = json.load(f).get("titles", {})
    except Exception:
        return {}
    cutoff = datetime.now() - timedelta(hours=DUP_TITLE_WINDOW_HOURS)
    kept = {}
    for k, v in titles.items():
        ts = v if isinstance(v, str) else (v or {}).get("ts", "")
        words = set() if isinstance(v, str) else set((v or {}).get("w") or [])
        try:
            if datetime.fromisoformat(ts) >= cutoff:
                kept[k] = {"ts": ts, "w": words}
        except Exception:
            continue
    return kept


def save_sent_titles(titles: dict):
    """최근 발송 제목 키 저장. 런이 바뀌어도 이어지도록 파일로 남긴다(merge_cache.py가 병합)."""
    try:
        os.makedirs(DATA_FOLDER, exist_ok=True)
        cutoff = datetime.now() - timedelta(hours=DUP_TITLE_WINDOW_HOURS)
        kept = {}
        for k, v in titles.items():
            ts = v if isinstance(v, str) else (v or {}).get("ts", "")
            words = set() if isinstance(v, str) else ((v or {}).get("w") or set())
            try:
                if datetime.fromisoformat(ts) >= cutoff:
                    kept[k] = {"ts": ts, "w": sorted(words)}
            except Exception:
                continue
        with open(SENT_TITLES_FILE, "w", encoding="utf-8") as f:
            json.dump({"titles": kept, "count": len(kept),
                       "window_hours": DUP_TITLE_WINDOW_HOURS}, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[WARNING] 발송 제목 기록 저장 실패: {e}")


def find_duplicate_title(key: str, sent_titles: dict, words: set = None, core: bool = False):
    """최근 발송 제목 중 같은 사건으로 볼 만큼 비슷한 것이 있으면 그 키를, 없으면 None.

    포스코 기사(core=True)와 그 밖의 기사에 서로 다른 잣대를 쓴다.
      - 포스코 기사: 글자 유사도 0.85. 후속 기사를 놓치는 쪽이 훨씬 치명적이라 엄격하게 둔다.
      - 그 밖(속보·단독 등): 제목 '단어' 겹침 0.40. 글자 기준으로는 같은 사건도 잘 안 걸린다.
        [2026-09-21 실측] '강훈식 사의' 12건이 글자 0.85로는 12건 그대로 통과했다.
          · 강훈식 대통령 비서실장 사의 표명 / 강훈식, 李대통령에 사의 표명 / 靑 "강훈식…"
          단어 겹침 0.40이면 3건으로 묶인다. 같은 방식으로 DMZ 폭발 22→13건, 김승원 101→62건.
        [알려진 한계] 종목명만 다른 틀 기사는 같은 사건으로 볼 수 있다
          (예: '금호전기 VI 발동, 주가 급등' ⟸ '가온전선 VI 발동, 주가 급등').
          둘 다 증시단타 카테고리로 이미 빠지고, 포스코 기사는 잣대가 달라 영향이 없다.

    임계값 0.85 근거(실측, 2026-09-11 발송 419건 재생):
      - 0.85에서 차단되는 126건(30%) 중 점수 최하위 20쌍을 직접 확인 → 전부 같은 사건
        (예: '한전기술-포스코이앤씨, 원전 기술개발 협력 확대' ⟸ '한전기술, 포스코이앤씨와
        차세대 원전기술 협력 확대' 0.86)
      - '포스코 노조 48시간 부분파업 종료' 뒤의 '…16일 2차 파업 예고'처럼 새 정보가 붙은
        후속 기사는 약 0.74로 통과한다. PR팀에는 이런 후속 기사를 놓치는 쪽이 더 치명적이라
        '포함률' 방식(이 쌍을 1.00으로 봄)은 쓰지 않고 전체 유사도만 쓴다.
    """
    if len(key) < DUP_TITLE_MIN_LEN:
        return None
    if key in sent_titles:
        return key
    for k, meta in sent_titles.items():
        prev_words = meta.get("w") if isinstance(meta, dict) else None
        if not core and words and prev_words:
            if _word_overlap(words, set(prev_words)) >= DUP_WORD_RATIO:
                return k
            continue
        sm = difflib.SequenceMatcher(None, key, k)
        if (sm.real_quick_ratio() >= DUP_TITLE_RATIO and sm.quick_ratio() >= DUP_TITLE_RATIO
                and sm.ratio() >= DUP_TITLE_RATIO):
            return k
    return None


def process_pending_queue_and_send(pending_queue: dict, sent_cache: set) -> tuple:
    """
    Pending 큐의 기사들을 텔레그램으로 전송 (개선된 버전)

    핵심 개선사항:
    - Pending 큐 기반 전송 (누락 방지)
    - 텔레그램 429 응답의 retry_after 헤더 처리
    - 재시도 횟수 추적 (최대 5회)
    - 전송 성공 시 pending에서 제거 + sent_cache 추가
    - 전송 실패 시 retry_count 증가, 최대 초과 시 제거

    Args:
        pending_queue: {url: {title, link, date, press, keyword, sentiment, retry_count, last_attempt, hash_id}}
        sent_cache: 전송 완료된 기사 URL 캐시

    Returns:
        tuple: (업데이트된 pending_queue, 업데이트된 sent_cache, 전송 성공 수)
    """
    import time
    import traceback

    try:
        bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        chat_id = os.getenv("TELEGRAM_CHAT_ID", "")

        print(f"[DEBUG] Pending 큐 처리 시작 - 대기 중인 기사: {len(pending_queue)}건")

        # 환경변수가 없으면 스킵
        if not bot_token or not chat_id:
            print("[DEBUG] ⚠️ 텔레그램 설정 없음 - 전송 스킵")
            return pending_queue, sent_cache, 0

        if not pending_queue:
            print("[DEBUG] Pending 큐 비어있음 - 전송할 기사 없음")
            return pending_queue, sent_cache, 0

        # [중복 발송 방지] 발송 직전 원격 캐시 병합 - 다른 발송 주체의 최근 발송분 반영
        sent_cache = merge_remote_sent_cache(sent_cache)
        sent_titles = load_sent_titles()   # 같은 사건 판별용 최근 발송 제목
        dup_skipped = 0
        cat_skipped = 0

        # 텔레그램 API URL
        api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"

        success_count = 0
        failed_count = 0
        max_retry_exceeded_count = 0
        MAX_MESSAGES_PER_RUN = 10  # 1회 실행당 최대 발송 건수 (보도자료 배포 시 다수 기사 대응)

        # Pending 큐를 날짜 순으로 정렬 (과거 → 최신 순서로 전송)
        urls_to_remove = []

        # 날짜 기준으로 정렬 (오래된 기사부터 전송)
        sorted_items = sorted(
            pending_queue.items(),
            key=lambda x: x[1].get("date", ""),  # 날짜 문자열로 정렬 (YYYY-MM-DD HH:MM 형식)
            reverse=False  # False = 오름차순 (과거 → 최신)
        )

        for url, article in sorted_items:
            # 1회 실행 최대 발송 건수 초과 시 중단 (캐시 리셋 등 이상 상황 대비)
            if success_count >= MAX_MESSAGES_PER_RUN:
                print(f"[DEBUG] ⚠️ 1회 실행 최대 발송 건수({MAX_MESSAGES_PER_RUN}건) 도달 - 나머지는 다음 실행에 전송")
                break
            title = article.get("title", "제목 없음")
            link = article.get("link", url)
            date = article.get("date", "")
            press = article.get("press", "")
            keyword = article.get("keyword", "")
            sentiment = article.get("sentiment", "pos")
            retry_count = article.get("retry_count", 0)

            # 최대 재시도 초과 체크
            if retry_count >= MAX_PENDING_RETRY:
                print(f"[DEBUG] ❌ 최대 재시도 초과 ({retry_count}회) - 제거: {title[:50]}...")
                urls_to_remove.append(url)
                max_retry_exceeded_count += 1
                continue

            # 이미 전송된 기사 체크 (동시 실행 race condition 방지)
            url_normalized = _normalize_url(link)
            if link in sent_cache or url_normalized in sent_cache:
                print(f"[DEBUG] ⏭️ 이미 전송된 기사 - 스킵: {title[:50]}...")
                urls_to_remove.append(url)
                continue

            # 오래된 pending 기사 폐기 (기본 1시간 초과 시 조용히 제거)
            # [중복 재전송 방지] Streamlit Cloud 재배포 시 신선한 컨테이너가 repo에 커밋된
            # pending 백로그를 다시 처리하며 '이미 보낸 기사'를 재전송하는 문제를 막는다.
            # 발송 경로(Streamlit)는 sent_cache를 repo에 커밋하지 못해(휘발성 FS + push 토큰 부재)
            # 재배포 후 발송 이력을 잃는다. 따라서 발행 후 오래된(=직전 컨테이너가 이미 처리했을)
            # pending은 발송하지 않고 폐기한다. 값은 PENDING_MAX_AGE_HOURS 환경변수로 조정 가능.
            MAX_PENDING_ARTICLE_AGE_HOURS = int(os.getenv("PENDING_MAX_AGE_HOURS", "6"))
            try:
                article_dt = pd.to_datetime(date, errors="coerce")
                if pd.notna(article_dt):
                    _KST = timezone(timedelta(hours=9))
                    now_kst = datetime.now(_KST).replace(tzinfo=None)
                    age_hours = (now_kst - article_dt).total_seconds() / 3600
                    if age_hours > MAX_PENDING_ARTICLE_AGE_HOURS:
                        print(f"[DEBUG] ⏭️ 오래된 pending 기사 폐기 ({age_hours:.1f}시간): {title[:40]}...")
                        urls_to_remove.append(url)
                        continue
            except Exception:
                pass

            # 같은 사건을 다른 매체가 보도한 기사면 보내지 않는다(웹 목록에는 그대로 남는다).
            # 발송한 것으로 간주해 sent_cache에 넣어야 다음 라운드에 다시 감지되지 않는다.
            # 포스코를 직접 다룬 기사는 어떤 필터도 세게 걸지 않는다.
            core = is_core_article(title)

            # 업무와 무관한 카테고리(스포츠·연예·사건사고·증시단타·정치일반·부동산)는 보내지 않는다.
            # 웹 뉴스 목록에는 그대로 남으므로, 필요하면 거기서 확인할 수 있다.
            cat = None if core or keyword in CATEGORY_BYPASS_KEYWORDS else is_irrelevant_category(title)
            if cat:
                print(f"[DEBUG] ⏭️ 무관 카테고리({cat}) - 스킵: {title[:50]}...")
                sent_cache.add(link)
                sent_cache.add(_normalize_url(link))
                urls_to_remove.append(url)
                cat_skipped += 1
                continue

            tkey = _title_key(title)
            twords = _title_words(title)
            if find_duplicate_title(tkey, sent_titles, twords, core):
                print(f"[DEBUG] ⏭️ 같은 사건 이미 발송 - 스킵: {title[:50]}...")
                sent_cache.add(link)
                sent_cache.add(_normalize_url(link))
                urls_to_remove.append(url)
                dup_skipped += 1
                continue

            # 매체명이 비어 있으면 링크에서 다시 뽑는다.
            # (pending 큐에 이미 쌓인 옛 항목은 press가 빈 채로 남아 있다)
            if not press:
                press = _publisher_from_link(link)

            message = format_news_message(title, press, date, link, keyword, sentiment)

            payload = {
                "chat_id": chat_id,
                "text": message,
                "parse_mode": "HTML",
                "disable_web_page_preview": True
            }

            response = None
            send_success = False

            try:
                # 텔레그램 API 호출 (timeout 강화: connect 3초, read 10초)
                response = requests.post(api_url, json=payload, timeout=(3, 10))

                if response.status_code == 200:
                    # 전송 성공
                    success_count += 1
                    send_success = True
                    print(f"[DEBUG] ✅ 메시지 전송 성공: {title[:50]}...")

                    # sent_cache에 추가
                    sent_cache.add(link)
                    sent_cache.add(_normalize_url(link))
                    if tkey:
                        sent_titles[tkey] = {"ts": datetime.now().isoformat(), "w": twords}

                    # pending에서 제거 예약
                    urls_to_remove.append(url)

                elif response.status_code == 429:
                    # Rate Limit - retry_after 헤더 체크
                    retry_after = None
                    try:
                        error_data = response.json()
                        retry_after = error_data.get("parameters", {}).get("retry_after")
                    except Exception:
                        pass

                    if retry_after:
                        print(f"[DEBUG] ⚠️ Rate Limit (429) - {retry_after}초 후 재시도 권장")
                        time.sleep(retry_after)
                    else:
                        print(f"[DEBUG] ⚠️ Rate Limit (429) - retry_after 없음, 5초 대기")
                        time.sleep(5)

                    # retry_count 증가
                    pending_queue[url]["retry_count"] = retry_count + 1
                    pending_queue[url]["last_attempt"] = datetime.now().isoformat()
                    failed_count += 1

                else:
                    # 기타 에러
                    print(f"[DEBUG] ❌ 전송 실패 ({response.status_code}): {title[:50]}...")
                    pending_queue[url]["retry_count"] = retry_count + 1
                    pending_queue[url]["last_attempt"] = datetime.now().isoformat()
                    failed_count += 1

            except requests.exceptions.Timeout:
                print(f"[DEBUG] ⏱️ 타임아웃: {title[:50]}...")
                pending_queue[url]["retry_count"] = retry_count + 1
                pending_queue[url]["last_attempt"] = datetime.now().isoformat()
                failed_count += 1

            except requests.exceptions.RequestException as e:
                print(f"[DEBUG] ❌ 네트워크 오류: {title[:50]}... - {str(e)}")
                pending_queue[url]["retry_count"] = retry_count + 1
                pending_queue[url]["last_attempt"] = datetime.now().isoformat()
                failed_count += 1

            except Exception as e:
                print(f"[DEBUG] ❌ 예상치 못한 오류: {title[:50]}... - {str(e)}")
                print(f"[DEBUG] 상세:\n{traceback.format_exc()}")
                pending_queue[url]["retry_count"] = retry_count + 1
                pending_queue[url]["last_attempt"] = datetime.now().isoformat()
                failed_count += 1

            finally:
                # 연결 누수 방지
                if response is not None:
                    response.close()

            # 메시지 간 딜레이: 성공 시 2초 대기 (5분 간격 분산 효과)
            # 실패 시 짧게 대기 (재시도 목적)
            if not send_success:
                time.sleep(0.5)  # 실패 시 500ms 대기
            else:
                time.sleep(2.0)  # 성공 시 2초 대기 (자연스러운 간격)

        save_sent_titles(sent_titles)
        if dup_skipped:
            print(f"[DEBUG] 🔁 같은 사건 중복 차단: {dup_skipped}건 (텔레그램 미발송, 웹 목록 유지)")
        if cat_skipped:
            print(f"[DEBUG] 🚫 무관 카테고리 차단: {cat_skipped}건 (텔레그램 미발송, 웹 목록 유지)")

        # Pending 큐에서 제거
        for url in urls_to_remove:
            pending_queue = remove_from_pending(url, pending_queue)

        # 전송 결과 통계
        print(f"[DEBUG] ✅ 전송 성공: {success_count}건")
        if failed_count > 0:
            print(f"[DEBUG] ⚠️ 전송 실패: {failed_count}건 (다음 사이클에 재시도)")
        if max_retry_exceeded_count > 0:
            print(f"[DEBUG] ❌ 최대 재시도 초과: {max_retry_exceeded_count}건 (영구 제거)")

        total = success_count + failed_count + max_retry_exceeded_count
        if total > 0:
            print(f"[DEBUG] 📊 전송 성공률: {success_count/total*100:.1f}% ({success_count}/{total})")

        return pending_queue, sent_cache, success_count

    except Exception as e:
        print(f"[DEBUG] ❌ Pending 큐 처리 예외: {str(e)}")
        print(f"[DEBUG] 상세:\n{traceback.format_exc()}")
        return pending_queue, sent_cache, 0


def send_telegram_notification(new_articles: list, sent_cache: set) -> set:
    """
    [레거시 호환성 유지] 신규 기사를 텔레그램으로 전송

    실제 전송은 pending 큐를 통해 처리됨.
    이 함수는 하위 호환성을 위해 유지.

    Args:
        new_articles: 신규 기사 리스트
        sent_cache: 전송 완료된 기사 캐시

    Returns:
        업데이트된 sent_cache
    """
    # 이 함수는 레거시 호환성을 위해 유지
    # 실제 로직은 process_pending_queue_and_send()로 이동
    print(f"[DEBUG] send_telegram_notification 호출 (레거시) - {len(new_articles)}건")
    return sent_cache


# ======================== 시스템 상태 관리 ========================

RUN_STATUS_FILE = os.path.join(DATA_FOLDER, "run_status.json")


def update_run_status(success: bool, articles_collected: int, new_articles: int,
                      telegram_sent: int, error_message: str = None):
    """
    실행 상태 업데이트 및 연속 실패 추적

    Args:
        success: 실행 성공 여부
        articles_collected: 수집된 기사 수
        new_articles: 신규 기사 수
        telegram_sent: 텔레그램 발송 수
        error_message: 에러 메시지 (실패 시)
    """
    try:
        os.makedirs(DATA_FOLDER, exist_ok=True)

        # 기존 상태 로드
        status_data = {
            "consecutive_failures": 0,
            "last_success_time": None,
            "total_runs": 0,
            "total_failures": 0
        }

        if os.path.exists(RUN_STATUS_FILE):
            try:
                with open(RUN_STATUS_FILE, 'r', encoding='utf-8') as f:
                    status_data = json.load(f)
            except Exception:
                pass

        # 상태 업데이트
        now = datetime.now()
        status_data["total_runs"] = status_data.get("total_runs", 0) + 1
        status_data["last_run_time"] = now.isoformat()

        # 일별 스캔 횟수 추적 (모닝 브리핑에서 "실제 0건 vs 시스템 다운" 구분용)
        today = now.strftime("%Y-%m-%d")
        if status_data.get("today_date") != today:
            # 날짜가 바뀌었으면 어제 기록 보존 후 오늘 카운터 초기화
            status_data["yesterday_date"] = status_data.get("today_date", "")
            status_data["yesterday_runs"] = status_data.get("today_runs", 0)
            status_data["today_date"] = today
            status_data["today_runs"] = 1
        else:
            status_data["today_runs"] = status_data.get("today_runs", 0) + 1

        if success:
            status_data["consecutive_failures"] = 0
            status_data["last_success_time"] = now.isoformat()
            status_data["last_success_stats"] = {
                "articles_collected": articles_collected,
                "new_articles": new_articles,
                "telegram_sent": telegram_sent
            }
        else:
            status_data["consecutive_failures"] = status_data.get("consecutive_failures", 0) + 1
            status_data["total_failures"] = status_data.get("total_failures", 0) + 1
            status_data["last_error"] = error_message

        # 파일 저장
        with open(RUN_STATUS_FILE, 'w', encoding='utf-8') as f:
            json.dump(status_data, f, ensure_ascii=False, indent=2)

        # 연속 실패 경고
        if status_data["consecutive_failures"] >= 3:
            send_system_alert(
                f"🚨 *연속 {status_data['consecutive_failures']}회 실패*\n\n"
                f"뉴스 수집 시스템이 연속으로 실패하고 있습니다.\n"
                f"마지막 에러: {error_message or '알 수 없음'}"
            )

        print(f"[DEBUG] 실행 상태 업데이트: 연속 실패 {status_data['consecutive_failures']}회")

    except Exception as e:
        print(f"[WARNING] 실행 상태 업데이트 실패: {e}")


def check_api_quota_and_alert():
    """
    API 할당량 확인 및 경고 알림

    Returns:
        bool: API 사용 가능 여부
    """
    try:
        data = _load_api_usage_data()
        usage = data.get("count", 0)
        alerts_sent = data.get("alerts_sent", [])
        remaining = MAX_API_CALLS_PER_DAY - usage
        usage_percent = (usage / MAX_API_CALLS_PER_DAY) * 100

        print(f"[DEBUG] API 사용량: {usage:,}/{MAX_API_CALLS_PER_DAY:,} ({usage_percent:.1f}%)")

        # 임계값별로 '당일 1회만' 발송. alerts_sent(api_usage.json에 커밋·동기화)로
        # 매 라운드(3분)마다 반복 발송되던 문제를 차단. 높은 임계값을 먼저 확인.
        label, message = None, None
        if usage >= (MAX_API_CALLS_PER_DAY * 0.95) and "95" not in alerts_sent:
            label = "95"
            message = (
                f"🚨 *API 할당량 긴급*\n\n"
                f"사용량이 95%를 초과했습니다!\n"
                f"사용: {usage:,}/{MAX_API_CALLS_PER_DAY:,}\n"
                f"일부 키워드 수집이 중단될 수 있습니다.\n"
                f"(오늘 1회만 알림 — 자정 리셋)"
            )
        elif usage >= API_QUOTA_WARNING_THRESHOLD and "80" not in alerts_sent and "95" not in alerts_sent:
            label = "80"
            message = (
                f"⚠️ *API 할당량 경고*\n\n"
                f"Naver API 사용량: {usage:,}/{MAX_API_CALLS_PER_DAY:,}\n"
                f"사용률: {usage_percent:.1f}%\n"
                f"남은 호출 수: {remaining:,}\n"
                f"(오늘 1회만 알림 — 자정 리셋)"
            )

        if label:
            send_system_alert(message)
            # 발송 즉시 플래그 기록 (동일 라운드/타 프로세스의 재발송 방지)
            if label not in alerts_sent:
                alerts_sent.append(label)
            _write_api_usage(usage, alerts_sent)

        return usage < MAX_API_CALLS_PER_DAY

    except Exception as e:
        print(f"[WARNING] API 할당량 확인 실패: {e}")
        return True


def send_system_alert(message: str):
    """
    시스템 알림 전송 (중복 방지 포함)

    Args:
        message: 알림 메시지
    """
    try:
        bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        chat_id = os.getenv("TELEGRAM_CHAT_ID", "")

        if not bot_token or not chat_id:
            return

        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        payload = {
            "chat_id": chat_id,
            "text": message,
            "parse_mode": "Markdown"
        }

        response = requests.post(url, json=payload, timeout=10)
        if response.status_code == 200:
            print(f"[DEBUG] ✅ 시스템 알림 전송 성공")
        else:
            print(f"[DEBUG] ❌ 시스템 알림 전송 실패: {response.status_code}")

        response.close()

    except Exception as e:
        print(f"[DEBUG] ❌ 시스템 알림 예외: {e}")
