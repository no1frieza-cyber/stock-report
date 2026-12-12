import base64
import html
import json
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime

import feedparser
import requests
from google import genai
from google.genai import types

# ================= [1. 환경변수 (기존 GitHub Secrets 그대로 사용)] =================
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

# ================= [2. GitHub 웹 업로드 정보] =================
GITHUB_USER = "no1frieza-cyber"
GITHUB_REPO = "stock-report"
GITHUB_TOKEN = os.environ.get("MY_GITHUB_TOKEN", "")
TARGET_REPO_PATH = "kr_close.html"  # 고정 파일명(매 실행 시 덮어쓰기)
# ==============================================================

SAVE_DIR = "/tmp/stock" if os.environ.get("GITHUB_ACTIONS") == "true" else r"C:\stock"


def mkurl(host_parts, path=""):
    """복사 시 채팅 UI의 자동 링크 변환을 방지하기 위해 URL을 동적으로 조립"""
    return "https" + "://" + ".".join(host_parts) + path


HOST_M_NAVER = ["m", "stock", "naver", "com"]
HOST_FIN_NAVER = ["finance", "naver", "com"]
HOST_STK_NAVER = ["stock", "naver", "com"]
HOST_GNEWS = ["news", "google", "com"]
HOST_GFONT = ["fonts", "googleapis", "com"]
HOST_GSTATIC = ["fonts", "gstatic", "com"]
HOST_GH_API = ["api", "github", "com"]
HOST_GH_WEB = ["github", "com"]
HOST_TG_API = ["api", "telegram", "org"]
SISE_PATH = "/sise/sise_index" + ".naver"
DEAL_TREND_PATH = "/sise/investorDealTrendDay" + ".naver"
THEME_PATH = "/sise/theme" + ".naver"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}

EXCLUDED_KEYWORDS = ("ETF", "ETN", "인버스", "곱버스", "스팩", "SPAC")
ETF_BRANDS = (
    "KODEX", "TIGER", "RISE", "ACE", "SOL", "HANARO", "PLUS",
    "KIWOOM", "KOSEF", "KBSTAR", "ARIRANG", "TIMEFOLIO", "WON",
    "1Q", "KOACT", "BNK", "UNICORN", "FOCUS", "TRUSTON", "VITA",
    "HK", "마이티", "히어로즈", "에셋플러스", "파워", "마이다스",
    "TREX", "KINDEX", "SMART",
)

FALLBACK_MEGA_CODES = {
    "005930", "000660", "373220", "207940", "005380",
    "000270", "068270", "105560", "035420", "012450",
}

WEEKDAYS_KR = ["월", "화", "수", "목", "금", "토", "일"]


def parse_float(val, default=0.0):
    try:
        return float(str(val).replace(",", "").replace("%", "").replace("+", "").strip())
    except (ValueError, TypeError):
        return default


def parse_int(val, default=0):
    try:
        cleaned = str(val).replace(",", "").replace("+", "").replace("억", "").strip()
        return int(float(cleaned))
    except (ValueError, TypeError):
        return default


def is_excluded_stock(name, is_etf_etn=False):
    if is_etf_etn:
        return True
    upper_name = str(name).upper().strip()
    if any(kw in upper_name for kw in EXCLUDED_KEYWORDS):
        return True
    if any(upper_name.startswith(f"{brand} ") for brand in ETF_BRANDS):
        return True
    return False


def extract_signed_ratio(item):
    """네이버 API 등락률 부호 보정"""
    ratio = parse_float(item.get("fluctuationsRatio"), 0.0)
    comp = item.get("compareToPreviousPrice") or item.get("fluctuationsType") or {}
    code = str(comp.get("code", ""))
    name = str(comp.get("name", "")).upper()
    if code in ("4", "5") or name == "FALLING":
        return -abs(ratio)
    if code in ("1", "2") or name == "RISING":
        return abs(ratio)
    return ratio


def fmt_rate(rate):
    if rate > 0:
        return f"+{rate:.2f}%"
    if rate < 0:
        return f"{rate:.2f}%"
    return "0.00%"


def format_krw_short(val_krw):
    """원 단위 거래대금을 조/억 단위로 간결하게 표기"""
    if val_krw <= 0:
        return "-"
    eok = round(val_krw / 100_000_000)
    if eok >= 10_000:
        jo = eok // 10_000
        rem = eok % 10_000
        return f"{jo:,}조 {rem:,}억" if rem else f"{jo:,}조"
    if eok >= 1:
        return f"{eok:,}억"
    man = round(val_krw / 10_000)
    return f"{man:,}만"


def classify_market_tone(indices):
    """코스피·코스닥 마감 등락률 기준 장마감 톤 분류"""
    rates = [i["rate"] for i in indices[:2] if i["close"] != "-"]
    if not rates:
        return "마감"
    avg = sum(rates) / len(rates)
    has_pos = any(r > 0.15 for r in rates)
    has_neg = any(r < -0.15 for r in rates)

    if avg <= -2.0:
        return "급락 마감"
    if avg >= 2.0:
        return "급등 마감"
    if has_pos and has_neg and (max(rates) - min(rates)) >= 0.5:
        return "혼조 마감"
    if avg <= -0.3:
        return "하락 마감"
    if avg >= 0.3:
        return "상승 마감"
    return "보합 마감"


def get_latest_krx_traded_date():
    """휴장일 판별을 위해 네이버 증권 KRX 최근 거래일(YYYYMMDD) 조회"""
    url = mkurl(HOST_M_NAVER, "/api/stocks/priceTop/KOSPI?page=1&pageSize=1")
    try:
        res = requests.get(url, headers=HEADERS, timeout=10)
        if res.status_code == 200:
            stocks = res.json().get("stocks", [])
            if stocks:
                traded_at = str(stocks[0].get("localTradedAt", ""))
                return traded_at[:10].replace("-", "") if traded_at else ""
    except Exception as e:
        print(f"최근 거래일 조회 오류: {e}")
    return ""


def fetch_naver_index(code, label):
    """네이버 모바일 지수 API에서 코스피/코스닥/코스피200 종가·등락률·등락폭 조회"""
    url = mkurl(HOST_M_NAVER, f"/api/index/{code}/basic")
    result = {
        "name": label,
        "close": "-",
        "change": "-",
        "rate": 0.0,
        "rate_str": "0.00%",
        "direction": "flat",
    }
    try:
        res = requests.get(url, headers=HEADERS, timeout=10)
        if res.status_code != 200:
            return result
        data = res.json()
        close_price = str(data.get("closePrice", "-")).strip()
        diff = str(data.get("compareToPreviousClosePrice", "0")).strip()
        ratio = parse_float(data.get("fluctuationsRatio"), 0.0)
        comp = data.get("compareToPreviousPrice") or {}
        comp_code = str(comp.get("code", ""))
        comp_name = str(comp.get("name", "")).upper()

        if comp_code in ("4", "5") or comp_name == "FALLING":
            ratio = -abs(ratio)
            diff_val = -abs(parse_float(diff))
            direction = "down"
            rate_str = f"{ratio:.2f}%"
            diff_str = f"{diff_val:,.2f}p"
        elif comp_code in ("1", "2") or comp_name == "RISING":
            ratio = abs(ratio)
            diff_val = abs(parse_float(diff))
            direction = "up"
            rate_str = f"+{ratio:.2f}%"
            diff_str = f"+{diff_val:,.2f}p"
        else:
            direction = "flat"
            rate_str = "0.00%"
            diff_str = "0.00p"

        result.update(
            {
                "close": close_price,
                "change": diff_str,
                "rate": ratio,
                "rate_str": rate_str,
                "direction": direction,
            }
        )
    except Exception as e:
        print(f"지수 조회 오류({label}): {e}")
    return result


def fetch_futures_flow(traded_date):
    """네이버 증권 일별 투자자별 매매동향(선물 sosok=03)에서 개인·외국인·기관 순매수(억 원) 조회"""
    fut_flow = {"personal": None, "foreign": None, "institution": None}
    bizdate = traded_date if len(str(traded_date)) == 8 else datetime.now().strftime("%Y%m%d")
    url = mkurl(HOST_FIN_NAVER, f"{DEAL_TREND_PATH}?bizdate={bizdate}&sosok=03&page=1")
    try:
        res = requests.get(url, headers=HEADERS, timeout=10)
        if res.status_code != 200:
            return fut_flow
        text = res.content.decode("cp949", errors="ignore")
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", text, flags=re.DOTALL)
        for row in rows:
            cells = [
                re.sub(r"\s+", "", re.sub(r"<[^>]+>", "", c))
                for c in re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.DOTALL)
            ]
            if len(cells) >= 4 and re.match(r"^\d{2}\.\d{2}\.\d{2}$", cells[0]):
                fut_flow["personal"] = parse_int(cells[1])
                fut_flow["foreign"] = parse_int(cells[2])
                fut_flow["institution"] = parse_int(cells[3])
                break
    except Exception as e:
        print(f"선물 수급 조회 오류: {e}")
    return fut_flow


def fetch_investor_trend(market_code):
    """네이버 모바일 투자자별 매매동향 API(억 원) 조회 (실패 시 PC 페이지 폴백)"""
    flow = {"personal": None, "foreign": None, "institution": None}

    api_url = mkurl(HOST_M_NAVER, f"/api/index/{market_code}/trend")
    try:
        res = requests.get(api_url, headers=HEADERS, timeout=10)
        if res.status_code == 200:
            data = res.json()
            if isinstance(data, dict):
                if data.get("personalValue") is not None:
                    flow["personal"] = parse_int(data.get("personalValue"))
                if data.get("foreignValue") is not None:
                    flow["foreign"] = parse_int(data.get("foreignValue"))
                if data.get("institutionalValue") is not None:
                    flow["institution"] = parse_int(data.get("institutionalValue"))
                if all(v is not None for v in flow.values()):
                    return flow
    except Exception as e:
        print(f"모바일 수급 API 조회 오류({market_code}): {e}")

    pc_url = mkurl(HOST_FIN_NAVER, f"{SISE_PATH}?code={market_code}")
    try:
        res = requests.get(pc_url, headers=HEADERS, timeout=10)
        if res.status_code == 200:
            text = res.content.decode("cp949", errors="ignore")
            for label, key in (("개인", "personal"), ("외국인", "foreign"), ("기관", "institution")):
                m = re.search(rf"{label}\s*</dt>\s*<dd[^>]*>\s*<span[^>]*>([+-]?[\d,]+)억", text)
                if m and flow[key] is None:
                    flow[key] = parse_int(m.group(1))
    except Exception as e:
        print(f"PC 수급 조회 오류({market_code}): {e}")

    return flow


def fetch_kr_mega_cap_codes(top_n=10):
    """코스피 시가총액 상위 10개 개별주 코드 조회 (대형주 집중도 계산용)"""
    codes = set()
    url = mkurl(HOST_M_NAVER, "/api/stocks/marketValue/KOSPI?page=1&pageSize=25")
    try:
        res = requests.get(url, headers=HEADERS, timeout=10)
        if res.status_code == 200:
            for item in res.json().get("stocks", []):
                name = str(item.get("stockName", "")).strip()
                code = str(item.get("itemCode", "")).strip()
                end_type = str(item.get("stockEndType", "")).lower()
                is_etf = end_type in ("etf", "etn")
                if not code or is_excluded_stock(name, is_etf):
                    continue
                codes.add(code)
                if len(codes) >= top_n:
                    break
    except Exception as e:
        print(f"코스피 시총 상위 조회 오류: {e}")

    return codes if len(codes) >= 5 else FALLBACK_MEGA_CODES


def fetch_kr_top_stocks():
    """네이버 모바일 거래대금 상위 API에서 코스피/코스닥 개별주 100종목 + 시장별 거래대금 비중 수집"""
    stocks = []
    seen = set()
    market_totals = {"KOSPI": 0, "KOSDAQ": 0}

    for market, mkt_label in (("KOSPI", "코스피"), ("KOSDAQ", "코스닥")):
        for page in (1, 2):
            url = mkurl(HOST_M_NAVER, f"/api/stocks/priceTop/{market}?page={page}&pageSize=100")
            try:
                res = requests.get(url, headers=HEADERS, timeout=10)
                if res.status_code != 200:
                    break
                rows = res.json().get("stocks", [])
                if not rows:
                    break
                for item in rows:
                    name = str(item.get("stockName", "")).strip()
                    code = str(item.get("itemCode", "")).strip()
                    if not name or not code or code in seen:
                        continue

                    raw_val = parse_int(item.get("accumulatedTradingValueRaw"))
                    if raw_val == 0:
                        raw_val = parse_int(item.get("accumulatedTradingValue")) * 1_000_000

                    end_type = str(item.get("stockEndType", "")).lower()
                    is_etf = end_type in ("etf", "etn")
                    if is_excluded_stock(name, is_etf):
                        continue

                    seen.add(code)
                    if raw_val > 0:
                        market_totals[market] += raw_val

                    rate = extract_signed_ratio(item)
                    stocks.append(
                        {
                            "name": name,
                            "code": code,
                            "market": mkt_label,
                            "market_code": market,
                            "rate": rate,
                            "rate_str": fmt_rate(rate),
                            "val": raw_val,
                            "val_str": format_krw_short(raw_val),
                            "trade_amount_eok": round(raw_val / 100_000_000),
                        }
                    )
            except Exception as e:
                print(f"거래대금 상위 조회 오류({market} p{page}): {e}")
                break

    stocks.sort(key=lambda x: x["val"], reverse=True)
    return stocks[:100], market_totals


def fetch_kr_rising_and_limit_up():
    """네이버 모바일 상승률 상위 API에서 상한가 종목 + 중소형 강세 테마 후보군(5%↑) 함께 수집"""
    limit_ups = []
    rising_candidates = []
    seen = set()

    for market, mkt_label in (("KOSPI", "코스피"), ("KOSDAQ", "코스닥")):
        url = mkurl(HOST_M_NAVER, f"/api/stocks/up/{market}?page=1&pageSize=60")
        try:
            res = requests.get(url, headers=HEADERS, timeout=10)
            if res.status_code != 200:
                continue
            for item in res.json().get("stocks", []):
                name = str(item.get("stockName", "")).strip()
                code = str(item.get("itemCode", "")).strip()
                if not name or not code or code in seen:
                    continue

                end_type = str(item.get("stockEndType", "")).lower()
                is_etf = end_type in ("etf", "etn")
                if is_excluded_stock(name, is_etf):
                    continue

                comp_code = str((item.get("compareToPreviousPrice") or {}).get("code", ""))
                ratio = extract_signed_ratio(item)
                raw_val = parse_int(item.get("accumulatedTradingValueRaw"))
                if raw_val == 0:
                    raw_val = parse_int(item.get("accumulatedTradingValue")) * 1_000_000
                eok = round(raw_val / 100_000_000)

                seen.add(code)
                entry = {
                    "name": name,
                    "code": code,
                    "market": mkt_label,
                    "rate": ratio,
                    "rate_str": fmt_rate(ratio),
                    "val": raw_val,
                    "val_str": format_krw_short(raw_val),
                    "trade_amount_eok": eok,
                    "close": str(item.get("closePrice", "-")).strip(),
                }

                is_limit = comp_code == "1" or ratio >= 29.5
                if is_limit:
                    limit_ups.append(entry)

                # 상한가이거나(거래대금 무관), 5% 이상 상승 + 거래대금 10억 이상인 종목만 테마 후보로 채택
                if is_limit or (ratio >= 5.0 and eok >= 10):
                    rising_candidates.append(entry)
        except Exception as e:
            print(f"상승률 상위 조회 오류({market}): {e}")

    limit_ups.sort(key=lambda x: (x["rate"], x["val"]), reverse=True)
    rising_candidates.sort(key=lambda x: (x["trade_amount_eok"], x["rate"]), reverse=True)
    return limit_ups, rising_candidates


def fetch_naver_top_themes(limit=10):
    """네이버 증권 테마별 시세 페이지에서 당일 상승률 상위 테마명 및 주도주 참고 목록 수집"""
    themes = []
    url = mkurl(HOST_FIN_NAVER, THEME_PATH)
    try:
        res = requests.get(url, headers=HEADERS, timeout=10)
        if res.status_code != 200:
            return themes
        text = res.content.decode("cp949", errors="ignore")
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", text, flags=re.DOTALL)
        for row in rows:
            if "sise_group_detail" not in row:
                continue
            tds = re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.DOTALL)
            if len(tds) < 4:
                continue
            name = re.sub(r"<[^>]+>", "", tds[0]).strip()
            rate = re.sub(r"\s+", "", re.sub(r"<[^>]+>", "", tds[1]))
            leaders = [
                re.sub(r"<[^>]+>", "", a).strip()
                for a in re.findall(r"<a[^>]*item/main[^>]*>(.*?)</a>", row, flags=re.DOTALL)
            ]
            if name and rate:
                themes.append({"theme": name, "avg_rate": rate, "leaders": leaders[:2]})
            if len(themes) >= limit:
                break
    except Exception as e:
        print(f"네이버 테마 상위 조회 오류(무시하고 진행): {e}")
    return themes


def fetch_market_news():
    """구글 뉴스 RSS에서 당일 국내 증시 마감·특징주 실제 기사 수집"""
    queries = [
        "코스피 코스닥 장마감",
        "국내 증시 특징주 강세 테마",
        "외국인 기관 순매수 코스피 마감",
    ]
    articles = []
    seen_titles = set()

    for q in queries:
        encoded = urllib.parse.quote(q)
        rss_url = mkurl(HOST_GNEWS, f"/rss/search?q={encoded}+when:1d&hl=ko&gl=KR&ceid=KR:ko")
        try:
            feed = feedparser.parse(rss_url)
            for entry in feed.entries[:6]:
                title = str(getattr(entry, "title", "")).strip()
                link = str(getattr(entry, "link", "")).strip()
                if title and title not in seen_titles:
                    seen_titles.add(title)
                    articles.append({"title": title, "link": link})
        except Exception as e:
            print(f"뉴스 RSS 조회 오류({q}): {e}")

    return articles[:14]


def safe_parse_json_object(raw_text):
    text = str(raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end != -1 and end > start:
        text = text[start : end + 1]
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        cleaned = re.sub(r",\s*([\]}])", r"\1", text)
        return json.loads(cleaned)


def generate_briefing_with_gemini(
    traded_date_fmt,
    indices,
    flows,
    mkt_pcts,
    mega_pct,
    mega_desc,
    top5_val,
    top5_up,
    top5_down,
    limit_ups,
    theme_candidates,
    naver_themes,
    news_articles,
):
    """교차 검증된 실제 데이터만 입력해 팩트 엄수 요약 + Top5 테마 + 내러티브 Top3 + 강세 테마 3~4곳 + 의견 생성"""
    client = genai.Client(api_key=GEMINI_API_KEY)

    payload_summary = {
        "date": traded_date_fmt,
        "indices": indices,
        "investor_flow_eok_krw": flows,
        "market_share_pct": {k: round(v, 1) for k, v in mkt_pcts.items()},
        "mega_cap_share_pct": round(mega_pct, 1),
        "mega_cap_interpretation": mega_desc,
        "top5_trading_value": [
            {"code": s["code"], "name": s["name"], "market": s["market"], "rate": s["rate_str"], "val": s["val_str"]}
            for s in top5_val
        ],
        "top5_gainers": [{"name": s["name"], "market": s["market"], "rate": s["rate_str"], "val": s["val_str"]} for s in top5_up],
        "top5_losers": [{"name": s["name"], "market": s["market"], "rate": s["rate_str"], "val": s["val_str"]} for s in top5_down],
        "limit_up_stocks": [
            {"name": s["name"], "market": s["market"], "rate_str": s["rate_str"], "val_str": s["val_str"]}
            for s in limit_ups
        ],
        "strong_theme_candidates": [
            {"name": s["name"], "market": s["market"], "rate_str": s["rate_str"], "val_str": s["val_str"]}
            for s in theme_candidates[:65]
        ],
        "naver_rising_themes_hint": naver_themes,
        "today_news_headlines": [a["title"] for a in news_articles],
    }

    prompt = f"""
당신은 한국 증시 장마감 시황 애널리스트입니다.
아래 [검증된 당일 데이터]만 사용해 한국 증시 장마감 브리핑 JSON을 작성해 주세요.

[절대 규칙 - 허위 정보 금지]
1. 입력 데이터에 없는 종목명, 등락률, 거래대금, 수치, 뉴스 사건을 절대로 지어내지 마세요.
2. narratives(정확히 3개)는 반드시 today_news_headlines에 실제로 등장한 사건·지표·수급 이슈만 근거로 간결한 한국어 1문장씩 작성하세요.
3. top5_themes는 top5_trading_value에 있는 5개 종목의 code(6자리 문자열)를 키로, 각 기업의 핵심 산업/테마를 1~2단어 한국어로 간결하게 매핑하세요. (예: "AI 반도체", "메모리/HBM", "2차전지", "방산·우주", "조선·해양", "바이오", "자동차", "전력기기")
4. themes(오늘 강했던 핵심 테마 3~4곳)는 naver_rising_themes_hint, today_news_headlines, strong_theme_candidates를 종합해 실제로 여러 종목이 동반 강세를 보인 대표 테마 3~4개만 엄선하세요.
   - 각 테마의 stocks 배열에는 반드시 strong_theme_candidates 또는 limit_up_stocks에 존재하는 실제 종목만 4~6개 담고, 입력된 name, rate_str, val_str을 정확히 그대로 유지하세요.
   - 등락률이 높거나 거래대금이 크게 실린 핵심 주도주 1개를 첫 번째로 배치하고 is_leader: true로 지정하세요.
5. opinions(사실 기반 시황 의견 & 체크포인트 3건)는 입력된 지수·수급·대형주 집중도·뉴스 팩트에 근거한 객관적 해석과 단기 체크포인트만 작성하세요.
6. 모든 문자열 내부에 큰따옴표(") 대신 작은따옴표(')를 사용하세요.

[출력 JSON 형식]
{{
  "deck": "당일 장마감 핵심을 1~2문장으로 요약한 리드 문장",
  "overview_bullets": [
    "코스피·코스닥 마감 등락률 및 흐름 요약 1줄",
    "당일 강세 테마·거래대금 상위 종목 흐름 요약 1줄",
    "상한가 개수 및 외국인·기관 수급 포인트 1줄"
  ],
  "narratives": [
    "오늘 시장을 움직인 핵심 내러티브 1 (1문장)",
    "오늘 시장을 움직인 핵심 내러티브 2 (1문장)",
    "오늘 시장을 움직인 핵심 내러티브 3 (1문장)"
  ],
  "top5_themes": {{
    "005930": "메모리/반도체",
    "000660": "AI 반도체/HBM"
  }},
  "themes": [
    {{
      "name": "테마명 (예: 로봇, AI, 자동차 부품 등)",
      "reason": "2~3문장 상승 배경 (입력된 뉴스·종목 사실 기반)",
      "stocks": [
        {{"name": "종목명", "rate_str": "+28.64%", "val_str": "640억", "is_leader": true}}
      ]
    }}
  ],
  "opinions": [
    {{
      "title": "지수·수급 흐름 해석",
      "body": "외국인·기관 수급과 지수 마감 팩트에 기반한 해석 (2~3문장)"
    }},
    {{
      "title": "대형주 집중도 및 업종 차별화",
      "body": "코스피/코스닥 비중, 대형주 집중도, 거래대금 상위 종목에 기반한 해석 (2~3문장)"
    }},
    {{
      "title": "단기 체크포인트",
      "body": "다음 거래일 주목해야 할 핵심 변수 (2~3문장)"
    }}
  ]
}}

[검증된 당일 데이터]
{json.dumps(payload_summary, ensure_ascii=False, indent=2)}
"""

    models_to_try = [
        "gemini-3.5-flash-lite",
        "gemini-3.6-flash",
        "gemini-3.8-flash",
        "gemini-2.5-flash",
    ]
    last_err = None
    for model_name in models_to_try:
        for attempt in range(1, 3):
            try:
                print(f"Gemini 시황 분석 요청 중... ({model_name}, {attempt}/2)")
                res = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(response_mime_type="application/json"),
                )
                return safe_parse_json_object(res.text)
            except Exception as e:
                last_err = e
                print(f"[{model_name}] 오류({attempt}/2): {e}")
                if attempt < 2:
                    time.sleep(4)

    raise RuntimeError(f"Gemini 분석 실패: {last_err}")


def fmt_flow_cell(val):
    if val is None:
        return '<td class="flat">-</td>'
    if val > 0:
        return f'<td class="up">+{val:,}</td>'
    if val < 0:
        return f'<td class="down">{val:,}</td>'
    return '<td class="flat">0</td>'


def build_flow_svg(flows):
    """코스피·코스닥 현물 투자자별 수급을 정적 인라인 SVG 막대 차트로 생성"""
    vals = []
    for mkt in ("kospi", "kosdaq"):
        for k in ("personal", "foreign", "institution"):
            v = flows.get(mkt, {}).get(k)
            if v is not None:
                vals.append(abs(v))
    max_abs = max(vals) if vals else 1000
    scale_max = max(1000, ((max_abs // 1000) + 1) * 1000)

    zero_x = 400.0
    max_bar_w = 210.0

    groups_svg = []
    group_specs = [
        ("개인", "personal", 52),
        ("외국인", "foreign", 132),
        ("기관", "institution", 212),
    ]

    for idx, (label, key, base_y) in enumerate(group_specs):
        if idx > 0:
            groups_svg.append(
                f'<line x1="16" y1="{base_y - 12}" x2="684" y2="{base_y - 12}" stroke="#E2E8F0" stroke-width="1" />'
            )
        groups_svg.append(
            f'<text x="16" y="{base_y + 28}" font-family="Noto Sans KR, sans-serif" font-size="15" font-weight="700" fill="#0F172A">{label}</text>'
        )
        for m_idx, (mkt_key, mkt_label) in enumerate((("kospi", "코스피"), ("kosdaq", "코스닥"))):
            y = base_y + m_idx * 28
            v = flows.get(mkt_key, {}).get(key)
            val_num = v if v is not None else 0
            bar_w = (abs(val_num) / scale_max) * max_bar_w
            if val_num >= 0:
                rx = zero_x
                fill = "#B91C1C"
                txt_x = zero_x + bar_w + 8
                anchor = "start"
                txt_fill = "#991B1B"
                val_txt = f"+{val_num:,}" if v is not None else "-"
            else:
                rx = zero_x - bar_w
                fill = "#1D4ED8"
                txt_x = rx - 8
                anchor = "end"
                txt_fill = "#1E40AF"
                val_txt = f"{val_num:,}"
            groups_svg.append(
                f"""
                <g class="bar-group">
                  <title>{label} · {mkt_label}: {val_txt}억 원</title>
                  <text x="108" y="{y + 15}" text-anchor="end" font-family="Noto Sans KR, sans-serif" font-size="13" fill="#475569">{mkt_label}</text>
                  <rect x="{rx:.1f}" y="{y}" width="{max(bar_w, 2.0):.1f}" height="20" fill="{fill}" />
                  <text x="{txt_x:.1f}" y="{y + 15}" text-anchor="{anchor}" font-family="IBM Plex Mono, monospace" font-size="13" font-weight="600" fill="{txt_fill}">{val_txt}</text>
                </g>
                """
            )

    return f"""
    <svg class="flow-svg" viewBox="0 0 700 305" width="100%" role="img" aria-label="투자자별 코스피 및 코스닥 순매수 차트">
      <line x1="{zero_x}" y1="30" x2="{zero_x}" y2="275" stroke="#0F172A" stroke-width="1.5" />
      <rect x="400" y="6" width="12" height="12" fill="#B91C1C" />
      <text x="418" y="17" font-family="Noto Sans KR, sans-serif" font-size="13" fill="#0F172A">순매수 (+)</text>
      <rect x="502" y="6" width="12" height="12" fill="#1D4ED8" />
      <text x="520" y="17" font-family="Noto Sans KR, sans-serif" font-size="13" fill="#0F172A">순매도 (−)</text>
      {''.join(groups_svg)}
      <text x="{zero_x}" y="296" text-anchor="middle" font-family="Noto Sans KR, sans-serif" font-size="13" fill="#475569">현물 순매수 / 순매도 (단위: 억 원)</text>
    </svg>
    """


def render_briefing_html(
    traded_date_fmt,
    tone,
    updated_str,
    indices,
    flows,
    mkt_pcts,
    mega_pct,
    mega_desc,
    top5_val,
    top5_up,
    top5_down,
    limit_ups,
    stock_val_lookup,
    analysis,
    news_articles,
):
    deck = html.escape(str(analysis.get("deck", "")))

    overview_lis = "".join(
        f"<li>{html.escape(str(b))}</li>" for b in (analysis.get("overview_bullets") or [])[:3]
    )
    narratives = [str(n).strip() for n in (analysis.get("narratives") or [])[:3] if str(n).strip()]
    narrative_lis = (
        "".join(f"<li>{html.escape(n)}</li>" for n in narratives)
        or "<li>확인된 주요 마감 기사가 부족합니다.</li>"
    )

    indices_html = []
    for idx_item in indices:
        d_cls = "up" if idx_item["direction"] == "up" else ("down" if idx_item["direction"] == "down" else "flat")
        arrow = "▲" if idx_item["direction"] == "up" else ("▼" if idx_item["direction"] == "down" else "-")
        indices_html.append(
            f"""
            <div class="index-item">
              <div class="index-name">{html.escape(idx_item['name'])}</div>
              <div class="index-val">{html.escape(idx_item['close'])}</div>
              <div class="index-chg {d_cls}">{html.escape(idx_item['rate_str'])} {arrow} <span class="index-pts">({html.escape(idx_item['change'])})</span></div>
            </div>
            """
        )

    top5_themes = analysis.get("top5_themes") if isinstance(analysis.get("top5_themes"), dict) else {}
    top5_rows = []
    for rank, s in enumerate(top5_val, 1):
        theme = str(top5_themes.get(s["code"]) or top5_themes.get(s["name"]) or "-").strip() or "-"
        r_cls = "up" if s["rate"] > 0 else ("down" if s["rate"] < 0 else "flat")
        top5_rows.append(
            f"""
            <tr>
              <td class="mono">{rank}</td>
              <td class="stock-cell">{html.escape(s['name'])} <span class="ticker">{html.escape(s['market'])}</span></td>
              <td><span class="theme-pill">{html.escape(theme)}</span></td>
              <td class="mono">{html.escape(s['val_str'])}</td>
              <td class="mono {r_cls}">{html.escape(s['rate_str'])}</td>
            </tr>
            """
        )

    def build_rank_list(items, is_up=True):
        if not items:
            return '<p class="table-note">해당 종목이 없습니다.</p>'
        cls = "up" if is_up else "down"
        lis = "".join(
            f"""
            <li>
              <span class="limit-name">{html.escape(s['name'])}<span class="limit-mkt">{html.escape(s['market'])}</span></span>
              <span class="limit-right"><span class="limit-pct {cls}">{html.escape(s['rate_str'])}</span><span class="limit-val">{html.escape(s.get('val_str', '-'))}</span></span>
            </li>
            """
            for s in items
        )
        return f'<ol class="limit-list">{lis}</ol>'

    if limit_ups:
        limit_lis = "".join(
            f"""
            <li>
              <span class="limit-name">{html.escape(s['name'])}<span class="limit-mkt">{html.escape(s['market'])}</span></span>
              <span class="limit-right"><span class="limit-pct up">{html.escape(s['rate_str'])}</span><span class="limit-val">{html.escape(s.get('val_str', '-'))}</span></span>
            </li>
            """
            for s in limit_ups
        )
        limit_body = f'<ol class="limit-list">{limit_lis}</ol>'
    else:
        limit_body = '<p class="table-note">당일 확인된 상한가 종목이 없습니다.</p>'

    themes_html = []
    for t_idx, theme in enumerate((analysis.get("themes") or [])[:4], 1):
        t_name = html.escape(str(theme.get("name", "")))
        t_reason = html.escape(str(theme.get("reason", "")))
        st_lis = []
        for s_idx, st in enumerate((theme.get("stocks") or [])[:6]):
            raw_name = str(st.get("name", "")).strip()
            s_name = html.escape(raw_name)
            s_rate = html.escape(str(st.get("rate_str", "")))
            s_val = html.escape(str(stock_val_lookup.get(raw_name) or st.get("val_str") or "-"))
            is_leader = bool(st.get("is_leader")) or s_idx == 0
            cls_attr = ' class="leader"' if is_leader else ""
            star = " ★" if is_leader else ""
            st_lis.append(
                f'<li{cls_attr}><span class="stock-name">{s_name}{star}</span>'
                f'<span class="stock-meta"><span class="stock-chg">{s_rate}</span><span class="stock-val">{s_val}</span></span></li>'
            )
        themes_html.append(
            f"""
            <div class="theme-col">
              <div class="theme-rank">{t_idx:02d}</div>
              <h3>{t_name}</h3>
              <p class="theme-desc">{t_reason}</p>
              <ul class="stock-list">{''.join(st_lis)}</ul>
            </div>
            """
        )

    opinions_html = "".join(
        f"""
        <div class="opinion-item">
          <h3>{html.escape(str(op.get('title', '')))}</h3>
          <p>{html.escape(str(op.get('body', '')))}</p>
        </div>
        """
        for op in (analysis.get("opinions") or [])[:3]
    )

    sources_lis = "".join(
        f'<li><a href="{html.escape(a["link"])}" target="_blank" rel="noopener noreferrer">{html.escape(a["title"])}</a></li>'
        for a in news_articles[:6]
        if a.get("link", "").startswith("http")
    )

    flow_svg = build_flow_svg(flows)
    kp, kq, ft = flows["kospi"], flows["kosdaq"], flows["futures"]
    gfont_base = mkurl(HOST_GFONT)
    gstatic_base = mkurl(HOST_GSTATIC)
    gfont_css = mkurl(
        HOST_GFONT,
        "/css2?family=IBM+Plex+Mono:wght@400;500;600&family=Noto+Sans+KR:wght@400;500;700;900&display=swap",
    )

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta http-equiv="Cache-Control" content="no-cache, no-store, must-revalidate">
  <title>한국 증시 장마감 시황 브리핑 · {html.escape(traded_date_fmt)}</title>
  <link rel="preconnect" href="{gfont_base}">
  <link rel="preconnect" href="{gstatic_base}" crossorigin>
  <link href="{gfont_css}" rel="stylesheet">
  <style>
    :root {{
      --paper: #FFFFFF;
      --ink: #0F172A;
      --ink2: #334155;
      --mute: #475569;
      --hair: #CBD5E1;
      --accent: #B91C1C;
      --accent-text: #991B1B;
      --accent-2: #1D4ED8;
      --accent-2-text: #1E40AF;
      --band-bg: #0F172A;
      --band-ink: #FFFFFF;
      --band-mute: #CBD5E1;
      --band-gold: #FDE047;
      --pad-x: clamp(24px, 10.4vw, 112px);
    }}
    *, *::before, *::after {{ box-sizing: border-box; }}
    html {{
      background: var(--paper); color: var(--ink);
      font-family: 'Noto Sans KR', -apple-system, BlinkMacSystemFont, sans-serif;
      font-size: 16px; line-height: 1.65; word-break: keep-all; overflow-wrap: break-word;
    }}
    body {{ margin: 0; padding: 0 var(--pad-x) 92px; background: var(--paper); color: var(--ink); }}
    main {{ display: grid; grid-template-columns: repeat(12, minmax(0, 1fr)); column-gap: 24px; }}
    .col-full {{ grid-column: 1 / -1; }}
    .sec-s {{ margin-top: 64px; }}
    .hero-band {{
      grid-column: 1 / -1; margin-inline: calc(-1 * var(--pad-x));
      padding: 40px var(--pad-x) 44px; background: var(--band-bg); color: var(--band-ink);
    }}
    .hero-nav {{ margin-bottom: 18px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; }}
    .home-back {{
      display: inline-block; font-size: 13px; font-weight: 700; color: #0F172A;
      background: #FDE047; padding: 6px 14px; border-radius: 6px; text-decoration: none;
    }}
    .home-back:hover {{ filter: brightness(0.95); }}
    .updated-meta {{ font-family: 'IBM Plex Mono', monospace; font-size: 13px; color: var(--band-mute); }}
    .hero-top {{
      display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between;
      gap: 16px; border-bottom: 1px solid rgba(255, 255, 255, 0.22); padding-bottom: 18px;
    }}
    h1 {{ margin: 0; font-size: clamp(30px, 4vw, 46px); font-weight: 900; line-height: 1.15; letter-spacing: -0.025em; text-wrap: pretty; }}
    h1 .hl-gold {{ color: var(--band-gold); }}
    .hero-date {{ font-family: 'IBM Plex Mono', 'Noto Sans KR', monospace; font-size: 16px; font-weight: 600; color: var(--band-gold); white-space: nowrap; }}
    .tone-badge {{
      display: inline-block; margin-left: 10px; padding: 2px 10px; border-radius: 999px;
      font-size: 13px; font-weight: 700; background: rgba(253, 224, 71, 0.18); color: var(--band-gold);
      border: 1px solid rgba(253, 224, 71, 0.45); vertical-align: middle;
    }}
    .deck {{ margin: 18px 0 0; max-width: 68ch; font-size: 16px; line-height: 1.65; color: var(--band-mute); }}
    h2 {{
      margin: 0 0 20px; font-size: clamp(22px, 2.2vw, 28px); font-weight: 900; line-height: 1.25;
      letter-spacing: -0.02em; text-wrap: pretty; color: var(--ink); padding-top: 14px; border-top: 2px solid var(--ink);
    }}
    h3 {{ margin: 0 0 8px; font-size: 18px; font-weight: 800; line-height: 1.3; color: var(--ink); }}
    .two-col {{ display: grid; grid-template-columns: repeat(12, minmax(0, 1fr)); column-gap: 36px; row-gap: 36px; align-items: start; }}
    .span-7 {{ grid-column: span 7; }}
    .span-5 {{ grid-column: span 5; }}
    .span-6 {{ grid-column: span 6; }}
    .check-list {{ list-style: none; margin: 0; padding: 0; }}
    .check-list li {{ position: relative; padding: 13px 0 13px 26px; border-bottom: 1px solid var(--hair); font-size: 15px; font-weight: 500; }}
    .check-list li::before {{ content: "✓"; position: absolute; left: 0; top: 13px; font-weight: 900; }}
    .check-list li:last-child {{ border-bottom: none; }}
    .narrative-list {{ list-style: none; margin: 0; padding: 0; counter-reset: nar; }}
    .narrative-list li {{
      counter-increment: nar; position: relative; padding: 13px 0 13px 34px;
      border-bottom: 1px solid var(--hair); font-size: 15px; font-weight: 500; color: var(--ink);
    }}
    .narrative-list li::before {{
      content: "0" counter(nar); position: absolute; left: 0; top: 13px;
      font-family: 'IBM Plex Mono', monospace; font-size: 14px; font-weight: 700; color: var(--accent-2-text);
    }}
    .narrative-list li:last-child {{ border-bottom: none; }}
    .up {{ color: var(--accent-text); font-weight: 700; }}
    .down {{ color: var(--accent-2-text); font-weight: 700; }}
    .flat {{ color: var(--mute); }}
    .mono {{ font-family: 'IBM Plex Mono', monospace; }}
    .indices-strip {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); column-gap: 32px; row-gap: 24px; }}
    .index-item {{ padding-top: 16px; border-top: 1px solid var(--hair); }}
    .index-name {{ font-size: 14px; font-weight: 700; color: var(--mute); margin-bottom: 6px; }}
    .index-val {{ font-family: 'IBM Plex Mono', monospace; font-size: clamp(30px, 3.4vw, 44px); font-weight: 600; line-height: 1.1; white-space: nowrap; }}
    .index-chg {{ margin-top: 6px; font-family: 'IBM Plex Mono', monospace; font-size: 16px; font-weight: 600; white-space: nowrap; }}
    .index-pts {{ font-size: 14px; font-weight: 400; color: var(--mute); margin-left: 6px; }}
    .bar-row {{ margin-bottom: 14px; }}
    .bar-head {{ display: flex; justify-content: space-between; font-size: 14px; font-weight: 700; margin-bottom: 5px; }}
    .bar-track {{ width: 100%; height: 10px; background: #E2E8F0; border-radius: 999px; overflow: hidden; }}
    .bar-fill {{ height: 100%; background: #0F172A; border-radius: 999px; }}
    .bar-fill.mega {{ background: #1D4ED8; }}
    .mega-box {{ margin-top: 22px; padding-top: 16px; border-top: 1px solid var(--hair); }}
    .mega-desc {{ margin: 6px 0 0; font-size: 14px; color: var(--ink2); }}
    .table-wrap {{ overflow-x: auto; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 15px; }}
    .flow-table thead th {{ font-family: 'IBM Plex Mono', 'Noto Sans KR', monospace; font-size: 13px; font-weight: 600; color: var(--mute); text-align: right; padding: 10px; border-bottom: 2px solid var(--ink); white-space: nowrap; }}
    .flow-table thead th:first-child {{ text-align: left; padding-left: 0; }}
    .flow-table tbody td {{ padding: 14px 10px; border-bottom: 1px solid var(--hair); text-align: right; font-family: 'IBM Plex Mono', monospace; font-size: 15px; white-space: nowrap; }}
    .flow-table tbody td:first-child {{ text-align: left; padding-left: 0; font-family: 'Noto Sans KR', sans-serif; font-weight: 700; color: var(--ink); }}
    .top5-table thead th {{ font-size: 13px; font-weight: 700; color: var(--mute); text-align: left; padding: 10px 10px; border-bottom: 2px solid var(--ink); white-space: nowrap; }}
    .top5-table thead th:nth-child(4), .top5-table thead th:nth-child(5) {{ text-align: right; }}
    .top5-table tbody td {{ padding: 12px 10px; border-bottom: 1px solid var(--hair); vertical-align: middle; }}
    .top5-table tbody td:nth-child(4), .top5-table tbody td:nth-child(5) {{ text-align: right; white-space: nowrap; }}
    .stock-cell {{ font-weight: 700; color: var(--ink); }}
    .ticker {{ font-size: 12px; font-weight: 600; color: var(--mute); margin-left: 5px; }}
    .theme-pill {{
      display: inline-block; padding: 3px 10px; border-radius: 999px;
      background: #F1F5F9; color: #0F172A; font-size: 13px; font-weight: 700; white-space: nowrap;
    }}
    .table-note {{ margin: 10px 0 0; font-size: 13px; color: var(--mute); }}
    .limit-list {{ list-style: none; margin: 0; padding: 0; counter-reset: limit-cnt; }}
    .limit-list li {{ counter-increment: limit-cnt; position: relative; display: flex; justify-content: space-between; align-items: baseline; gap: 10px; padding: 10px 0 10px 26px; border-bottom: 1px solid var(--hair); font-size: 15px; }}
    .limit-list li::before {{ content: counter(limit-cnt); position: absolute; left: 0; top: 10px; font-family: 'IBM Plex Mono', monospace; font-size: 13px; font-weight: 600; color: var(--mute); }}
    .limit-name {{ font-weight: 700; color: var(--ink); }}
    .limit-mkt {{ font-size: 12px; font-weight: 500; color: var(--mute); margin-left: 6px; }}
    .limit-right {{ display: inline-flex; align-items: baseline; gap: 8px; white-space: nowrap; }}
    .limit-pct {{ font-family: 'IBM Plex Mono', monospace; font-size: 15px; font-weight: 700; }}
    .limit-val {{ font-family: 'IBM Plex Mono', monospace; font-size: 12.5px; color: var(--mute); }}
    figure {{ margin: 0; padding: 0; }}
    .fig-title {{ font-size: 20px; font-weight: 700; line-height: 1.3; margin: 0 0 14px; }}
    figcaption {{ margin-top: 10px; font-size: 13px; color: var(--mute); }}
    .flow-svg .bar-group {{ transition: opacity 0.15s ease; }}
    .flow-svg:hover .bar-group {{ opacity: 0.45; }}
    .flow-svg .bar-group:hover {{ opacity: 1; }}
    .themes-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); column-gap: 28px; row-gap: 36px; }}
    .theme-col {{ padding-top: 14px; border-top: 2px solid var(--ink); }}
    .theme-rank {{ font-family: 'IBM Plex Mono', monospace; font-size: 13px; font-weight: 600; color: var(--mute); margin-bottom: 4px; }}
    .theme-desc {{ margin: 0 0 14px; font-size: 14px; line-height: 1.55; color: var(--ink2); min-height: 4.5em; }}
    .stock-list {{ list-style: none; margin: 0; padding: 0; border-top: 1px solid var(--hair); }}
    .stock-list li {{ display: flex; justify-content: space-between; align-items: baseline; gap: 8px; padding: 9px 0; border-bottom: 1px solid var(--hair); font-size: 14px; }}
    .stock-list li.leader {{ border-bottom: 2px solid var(--accent-text); }}
    .stock-list li.leader .stock-name {{ font-weight: 900; color: var(--ink); }}
    .stock-name {{ font-weight: 600; color: var(--ink2); }}
    .stock-meta {{ display: inline-flex; align-items: baseline; gap: 8px; white-space: nowrap; }}
    .stock-chg {{ font-family: 'IBM Plex Mono', monospace; font-size: 13.5px; font-weight: 700; color: var(--accent-text); }}
    .stock-val {{ font-family: 'IBM Plex Mono', monospace; font-size: 12px; color: var(--mute); min-width: 44px; text-align: right; }}
    .opinion-grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); column-gap: 32px; row-gap: 24px; }}
    .opinion-item {{ padding-top: 14px; border-top: 1px solid var(--hair); }}
    .opinion-item p {{ margin: 0; font-size: 15px; line-height: 1.65; color: var(--ink2); }}
    .sources-list {{ margin: 0; padding-left: 20px; font-size: 14px; color: var(--ink2); }}
    .sources-list li {{ margin-bottom: 6px; }}
    .sources-list a {{ color: var(--accent-2-text); text-decoration: underline; text-underline-offset: 2px; }}
    .disclaimer {{ margin-top: 32px; padding-top: 16px; border-top: 1px solid var(--hair); font-size: 13px; color: var(--mute); }}
    @media screen and (max-width: 860px) {{ .span-7, .span-5, .span-6 {{ grid-column: 1 / -1; }} .indices-strip, .opinion-grid {{ grid-template-columns: 1fr; }} .theme-desc {{ min-height: auto; }} }}
  </style>
</head>
<body>
  <main>
    <header class="hero-band">
      <div class="hero-nav">
        <a class="home-back" href="index.html">← 메인 대시보드</a>
        <span class="updated-meta">자동 업데이트: {html.escape(updated_str)} KST</span>
      </div>
      <div class="hero-top">
        <h1>한국 증시 <span class="hl-gold">장마감</span> 시황 브리핑</h1>
        <div class="hero-date">{html.escape(traded_date_fmt)}<span class="tone-badge">{html.escape(tone)}</span></div>
      </div>
      <p class="deck">{deck}</p>
    </header>

    <section class="col-full sec-s">
      <h2>주요 지수 마감 현황</h2>
      <div class="indices-strip">{''.join(indices_html)}</div>
    </section>

    <section class="col-full sec-s">
      <div class="two-col">
        <div class="span-6">
          <h2>오늘 시장 한눈에</h2>
          <ul class="check-list">{overview_lis}</ul>
        </div>
        <div class="span-6">
          <h2>오늘 시장을 움직인 내러티브 Top 3</h2>
          <ol class="narrative-list">{narrative_lis}</ol>
        </div>
      </div>
    </section>

    <section class="col-full sec-s">
      <h2>오늘 강했던 핵심 테마</h2>
      <div class="themes-grid">{''.join(themes_html)}</div>
      <p class="table-note">★ 표시는 각 테마 핵심 주도주이며, 등락률과 당일 거래대금(코스피·코스닥 상승률·거래대금 상위 개별주 기준)을 함께 표기했습니다.</p>
    </section>

    <section class="col-full sec-s">
      <div class="two-col">
        <div class="span-5">
          <h2>시장별 비중 &amp; 대형주 집중도</h2>
          <div class="bar-row">
            <div class="bar-head"><span>코스피 (KOSPI)</span><span class="mono">{mkt_pcts['KOSPI']:.1f}%</span></div>
            <div class="bar-track"><div class="bar-fill" style="width:{min(mkt_pcts['KOSPI'], 100):.1f}%"></div></div>
          </div>
          <div class="bar-row">
            <div class="bar-head"><span>코스닥 (KOSDAQ)</span><span class="mono">{mkt_pcts['KOSDAQ']:.1f}%</span></div>
            <div class="bar-track"><div class="bar-fill" style="width:{min(mkt_pcts['KOSDAQ'], 100):.1f}%"></div></div>
          </div>
          <div class="mega-box">
            <div class="bar-head"><span>대형주(시총 Top 10) 거래대금 비중</span><span class="mono">{mega_pct:.1f}%</span></div>
            <div class="bar-track"><div class="bar-fill mega" style="width:{min(mega_pct, 100):.1f}%"></div></div>
            <p class="mega-desc">해석: <strong>{html.escape(mega_desc)}</strong> (상위 100개 개별주 거래대금 기준)</p>
          </div>
        </div>
        <div class="span-7">
          <h2>상위 거래대금 Top 5 (핵심 테마)</h2>
          <div class="table-wrap">
            <table class="top5-table">
              <thead>
                <tr><th>#</th><th>종목명</th><th>핵심 테마</th><th>거래대금</th><th>등락률</th></tr>
              </thead>
              <tbody>{''.join(top5_rows)}</tbody>
            </table>
          </div>
          <p class="table-note">ETF·ETN 제외, 네이버 증권 당일 정규장 마감 거래대금 상위 기준</p>
        </div>
      </div>
    </section>

    <section class="col-full sec-s">
      <div class="two-col">
        <div class="span-6">
          <h2>주요 상승 종목 Top 5</h2>
          {build_rank_list(top5_up, is_up=True)}
        </div>
        <div class="span-6">
          <h2>주요 하락 종목 Top 5</h2>
          {build_rank_list(top5_down, is_up=False)}
        </div>
      </div>
      <p class="table-note">ETF·ETN 제외, 당일 거래대금 상위 100개 개별주 중 등락률 기준 (우측: 등락률 · 거래대금)</p>
    </section>

    <section class="col-full sec-s">
      <div class="two-col">
        <div class="span-7">
          <h2>투자자별 수급 (단위: 억 원)</h2>
          <div class="table-wrap">
            <table class="flow-table">
              <thead>
                <tr><th>구분</th><th>코스피</th><th>코스닥</th><th>선물</th></tr>
              </thead>
              <tbody>
                <tr><td>개인</td>{fmt_flow_cell(kp['personal'])}{fmt_flow_cell(kq['personal'])}{fmt_flow_cell(ft['personal'])}</tr>
                <tr><td>외국인</td>{fmt_flow_cell(kp['foreign'])}{fmt_flow_cell(kq['foreign'])}{fmt_flow_cell(ft['foreign'])}</tr>
                <tr><td>기관</td>{fmt_flow_cell(kp['institution'])}{fmt_flow_cell(kq['institution'])}{fmt_flow_cell(ft['institution'])}</tr>
              </tbody>
            </table>
          </div>
          <p class="table-note">단위: 억 원 (순매수 +, 순매도 − · 네이버 증권 장마감 집계 기준)</p>
        </div>

        <div class="span-5">
          <h2>오늘 상한가 {len(limit_ups)}개</h2>
          {limit_body}
        </div>
      </div>
    </section>

    <section class="col-full sec-s">
      <figure>
        <div class="fig-title">투자자별 코스피·코스닥 현물 수급 흐름</div>
        {flow_svg}
        <figcaption>{html.escape(traded_date_fmt)} 장마감 기준 (단위: 억 원 · 자료: 네이버 증권)</figcaption>
      </figure>
    </section>

    <section class="col-full sec-s">
      <h2>사실 기반 시황 의견 &amp; 체크포인트</h2>
      <div class="opinion-grid">{opinions_html}</div>
    </section>

    <section class="col-full sec-s">
      <h2>참고 기사</h2>
      <ol class="sources-list">{sources_lis}</ol>
      <p class="disclaimer">위 정보는 투자 참고용으로 제공되는 정보이며, 투자에 대한 최종 책임은 투자자 본인에게 있습니다.</p>
    </section>
  </main>
</body>
</html>
"""


def upload_overwrite_github(repo_path, content_str, commit_message):
    """GitHub Contents API로 고정 경로 파일 덮어쓰기 업로드 (실패 시 예외 발생)"""
    if not GITHUB_TOKEN:
        raise RuntimeError("MY_GITHUB_TOKEN 환경변수가 설정되지 않았습니다.")

    api_url = mkurl(HOST_GH_API, f"/repos/{GITHUB_USER}/{GITHUB_REPO}/contents/{repo_path}")
    gh_headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    sha = None
    get_res = requests.get(api_url, headers=gh_headers, timeout=15)
    if get_res.status_code == 200:
        sha = get_res.json().get("sha")
    elif get_res.status_code != 404:
        raise RuntimeError(f"GitHub 기존 파일 조회 실패 ({get_res.status_code}): {get_res.text[:200]}")

    encoded = base64.b64encode(content_str.encode("utf-8")).decode("utf-8")
    payload = {"message": commit_message, "content": encoded}
    if sha:
        payload["sha"] = sha

    put_res = requests.put(api_url, headers=gh_headers, json=payload, timeout=20)
    if put_res.status_code in (200, 201):
        print(f"GitHub 덮어쓰기 업로드 완료: {repo_path}")
        return True

    raise RuntimeError(f"GitHub 업로드 실패 ({put_res.status_code}): {put_res.text[:200]}")


def send_telegram(text):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return
    url = mkurl(HOST_TG_API, f"/bot{TELEGRAM_TOKEN}/sendMessage")
    requests.post(
        url,
        json={"chat_id": TELEGRAM_CHAT_ID, "text": text[:4000], "disable_web_page_preview": True},
        timeout=10,
    )


def notify_failure(err):
    """자동 업데이트 실패 시 텔레그램으로 즉시 오류 알림 발송"""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    actions_url = mkurl(HOST_GH_WEB, f"/{GITHUB_USER}/{GITHUB_REPO}/actions")
    msg = (
        f"🚨 [한국 증시 장마감 브리핑] 자동 업데이트 실패\n"
        f"- 시각: {now_str} KST\n"
        f"- 원인: {type(err).__name__}: {str(err)[:350]}\n"
        f"- 로그 확인: {actions_url}"
    )
    try:
        send_telegram(msg)
        print("텔레그램 실패 알림 발송 완료")
    except Exception as tg_err:
        print(f"텔레그램 실패 알림 발송 중 오류: {tg_err}")


def main():
    now = datetime.now()
    today = now.strftime("%Y%m%d")
    is_force = "--force" in sys.argv

    traded_date = get_latest_krx_traded_date()
    if not is_force and traded_date and traded_date != today:
        print(f"[{today}] 한국 증시 휴장일입니다. (최근 거래일: {traded_date}) → 업데이트 생략")
        return

    dt_obj = datetime.strptime(traded_date, "%Y%m%d") if len(traded_date) == 8 else now
    traded_date_fmt = f"{dt_obj.strftime('%Y.%m.%d')} ({WEEKDAYS_KR[dt_obj.weekday()]})"
    updated_str = now.strftime("%Y-%m-%d %H:%M")

    print(f"[{traded_date_fmt}] 한국 증시 장마감 팩트 데이터 수집 시작...")
    kospi = fetch_naver_index("KOSPI", "코스피 (KOSPI)")
    kosdaq = fetch_naver_index("KOSDAQ", "코스닥 (KOSDAQ)")
    if kospi["close"] == "-" and kosdaq["close"] == "-":
        raise RuntimeError("코스피·코스닥 지수 데이터 수집에 실패해 덮어쓰기를 중단했습니다.")

    kospi200 = fetch_naver_index("KPI200", "코스피 200 (KOSPI 200)")
    fut_flow = fetch_futures_flow(traded_date)
    indices = [kospi, kosdaq, kospi200]
    tone = classify_market_tone(indices)

    flows = {
        "kospi": fetch_investor_trend("KOSPI"),
        "kosdaq": fetch_investor_trend("KOSDAQ"),
        "futures": fut_flow,
    }

    top100, market_totals = fetch_kr_top_stocks()
    if not top100:
        raise RuntimeError("국내 거래대금 상위 종목 데이터를 불러오지 못했습니다.")

    mkt_sum = sum(market_totals.values())
    if mkt_sum > 0:
        mkt_pcts = {k: (v / mkt_sum) * 100.0 for k, v in market_totals.items()}
    else:
        mkt_pcts = {"KOSPI": 0.0, "KOSDAQ": 0.0}

    mega_codes = fetch_kr_mega_cap_codes(top_n=10)
    total_val = sum(s["val"] for s in top100)
    mega_val = sum(s["val"] for s in top100 if s["code"] in mega_codes)
    mega_pct = (mega_val / total_val * 100.0) if total_val > 0 else 0.0
    if mega_pct >= 40.0:
        mega_desc = "대형주 쏠림 매우 강함"
    elif mega_pct >= 28.0:
        mega_desc = "대형주 쏠림 강함"
    elif mega_pct >= 18.0:
        mega_desc = "대형주 쏠림 보통"
    else:
        mega_desc = "중소형주 분산 장세"

    top5_val = top100[:5]
    top5_up = sorted([s for s in top100 if s["rate"] > 0], key=lambda x: x["rate"], reverse=True)[:5]
    top5_down = sorted([s for s in top100 if s["rate"] < 0], key=lambda x: x["rate"])[:5]

    limit_ups, rising_candidates = fetch_kr_rising_and_limit_up()

    # 거래대금 상위 100위 중 5%↑ + 코스피·코스닥 상승률 상위 강세주 통합 (중복 제거)
    cand_map = {}
    for s in rising_candidates:
        cand_map[s["code"]] = s
    for s in top100:
        if s["rate"] >= 5.0 and s["code"] not in cand_map:
            cand_map[s["code"]] = s
    theme_candidates = sorted(
        cand_map.values(),
        key=lambda x: (x["trade_amount_eok"], x["rate"]),
        reverse=True,
    )

    stock_val_lookup = {}
    for s in top100 + rising_candidates + limit_ups:
        if s.get("name") and s.get("val_str"):
            stock_val_lookup[s["name"]] = s["val_str"]

    naver_themes = fetch_naver_top_themes(limit=10)
    news_articles = fetch_market_news()

    analysis = generate_briefing_with_gemini(
        traded_date_fmt,
        indices,
        flows,
        mkt_pcts,
        mega_pct,
        mega_desc,
        top5_val,
        top5_up,
        top5_down,
        limit_ups,
        theme_candidates,
        naver_themes,
        news_articles,
    )

    html_doc = render_briefing_html(
        traded_date_fmt,
        tone,
        updated_str,
        indices,
        flows,
        mkt_pcts,
        mega_pct,
        mega_desc,
        top5_val,
        top5_up,
        top5_down,
        limit_ups,
        stock_val_lookup,
        analysis,
        news_articles,
    )

    os.makedirs(SAVE_DIR, exist_ok=True)
    local_path = os.path.join(SAVE_DIR, TARGET_REPO_PATH)
    with open(local_path, "w", encoding="utf-8") as f:
        f.write(html_doc)
    print(f"로컬 저장 완료: {local_path}")

    upload_overwrite_github(
        TARGET_REPO_PATH,
        html_doc,
        f"Update KR close briefing ({traded_date_fmt})",
    )

    page_url = mkurl([GITHUB_USER.lower(), "github", "io"], f"/{GITHUB_REPO}/{TARGET_REPO_PATH}")
    send_telegram(f"✅ 한국 증시 장마감 브리핑 업데이트 완료 ({traded_date_fmt})\n{page_url}")
    print("한국 증시 장마감 웹페이지 업데이트 완료!")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        notify_failure(exc)
        raise
