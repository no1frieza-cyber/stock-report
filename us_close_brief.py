import base64
import html
import json
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta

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
TARGET_REPO_PATH = "us_close.html"  # 고정 파일명(매 실행 시 덮어쓰기)
# ==============================================================

SAVE_DIR = "/tmp/stock" if os.environ.get("GITHUB_ACTIONS") == "true" else r"C:\stock"


def mkurl(host_parts, path=""):
    """복사 시 채팅 UI의 자동 링크 변환을 방지하기 위해 URL을 동적으로 조립"""
    return "https" + "://" + ".".join(host_parts) + path


HOST_API_NAVER = ["api", "stock", "naver", "com"]
HOST_YAHOO = ["query1", "finance", "yahoo", "com"]
HOST_GNEWS = ["news", "google", "com"]
HOST_GFONT = ["fonts", "googleapis", "com"]
HOST_GSTATIC = ["fonts", "gstatic", "com"]
HOST_GH_API = ["api", "github", "com"]
HOST_GH_WEB = ["github", "com"]
HOST_TG_API = ["api", "telegram", "org"]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}

US_EXCLUDED_TICKERS = {
    "SPY", "QQQ", "IWM", "DIA", "TQQQ", "SQQQ", "SOXL", "SOXS",
    "TSLL", "TSLS", "NVDL", "NVDS", "MSTU", "MSTX", "CONL", "UVXY",
    "VXX", "TLT", "HYG", "GLD", "SLV", "IBIT", "FBTC", "ARKK",
    "XLF", "XLE", "XLK", "SMH", "BOIL", "KOLD", "LABU", "YANG",
    "YINN", "FXI", "EEM", "VOO", "VTI", "SCHD", "JEPI", "JEPQ",
    "NVDX", "TSLT", "BITX", "BITU", "ETHA", "SH", "PSQ", "SDS",
}

US_EXCLUDED_KEYWORDS = (
    "ETF", "ETN", "PROSHARES", "DIREXION", "GRANITESHARES",
    "YIELDMAX", "DEFIANCE", "ISHARES", "SPDR", "VANGUARD",
    "INVESCO", "2X ", "3X ", "ULTRA ", "INVERSE ", "SHORT ",
    "LEVERAGED", "레버리지", "인버스", "트러스트", "TRUST",
)

MEGA_CAP_TICKERS = {
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "GOOG",
    "META", "TSLA", "AVGO", "BRK.B", "LLY", "TSM",
}


def parse_float(val, default=0.0):
    try:
        return float(str(val).replace(",", "").replace("%", "").replace("+", "").strip())
    except (ValueError, TypeError):
        return default


def is_excluded_us_stock(symbol, name, eng_name="", is_etf_etn=False):
    if is_etf_etn:
        return True
    sym = str(symbol).upper().strip()
    if sym in US_EXCLUDED_TICKERS:
        return True
    combined = f"{name} {eng_name}".upper()
    if any(kw in combined for kw in US_EXCLUDED_KEYWORDS):
        return True
    return False


def parse_us_trading_value(item):
    """네이버 해외주식 거래대금(USD) 파싱"""
    raw = item.get("accumulatedTradingValueRaw")
    if raw is not None and str(raw).strip() != "":
        val = parse_float(raw, 0.0)
        if val > 0:
            return val

    text = str(item.get("accumulatedTradingValue", "")).replace(",", "").replace("$", "").strip()
    if not text:
        return 0.0

    if any(u in text for u in ("조", "억", "백만", "만", "천")):
        total = 0.0
        for unit, mult in (("조", 1e12), ("억", 1e8), ("백만", 1e6), ("만", 1e4), ("천", 1e3)):
            m = re.search(rf"(\d+(?:\.\d+)?)\s*{unit}", text)
            if m:
                total += float(m.group(1)) * mult
        if total > 0:
            return total

    upper = text.upper()
    m = re.match(r"^([0-9.]+)\s*([BMK])$", upper)
    if m:
        mult = {"B": 1e9, "M": 1e6, "K": 1e3}[m.group(2)]
        return float(m.group(1)) * mult

    return parse_float(text, 0.0)


def format_usd(val_usd):
    if val_usd <= 0:
        return "-"
    if val_usd >= 1e9:
        return f"${val_usd / 1e9:.2f}B"
    if val_usd >= 1e6:
        return f"${val_usd / 1e6:.1f}M"
    return f"${val_usd:,.0f}"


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


def fetch_yahoo_index(symbol, label):
    """야후 파이낸스 차트 API 폴백"""
    url = mkurl(HOST_YAHOO, f"/v8/finance/chart/{urllib.parse.quote(symbol)}?range=5d&interval=1d")
    res = requests.get(url, headers=HEADERS, timeout=10)
    if res.status_code != 200:
        return None
    result = res.json()["chart"]["result"][0]
    meta = result.get("meta", {})
    closes = [
        c for c in result.get("indicators", {}).get("quote", [{}])[0].get("close", [])
        if c is not None
    ]
    price = meta.get("regularMarketPrice") or (closes[-1] if closes else None)
    if price is None:
        return None
    prev = meta.get("previousClose") or (closes[-2] if len(closes) >= 2 else None)
    diff = (price - prev) if prev else 0.0
    ratio = (diff / prev * 100.0) if prev and prev != 0 else 0.0
    direction = "up" if ratio > 0 else ("down" if ratio < 0 else "flat")
    diff_str = f"+{diff:,.2f}p" if diff > 0 else (f"{diff:,.2f}p" if diff < 0 else "0.00p")

    ts = meta.get("regularMarketTime")
    traded_date = ""
    if ts:
        traded_date = (datetime.utcfromtimestamp(ts) - timedelta(hours=5)).strftime("%Y%m%d")

    return {
        "name": label,
        "close": f"{price:,.2f}",
        "change": diff_str,
        "rate": ratio,
        "rate_str": fmt_rate(ratio),
        "direction": direction,
        "traded_date": traded_date,
    }


def fetch_us_indices():
    """다우·S&P500·나스닥 종가 및 등락률 조회 (네이버 기본 + 야후 폴백)"""
    specs = [
        ("다우 (DOW)", ".DJI", "^DJI"),
        ("S&P 500", ".INX", "^GSPC"),
        ("나스닥 (NASDAQ)", ".IXIC", "^IXIC"),
    ]
    results = []
    for label, naver_code, yahoo_code in specs:
        item = None
        url = mkurl(HOST_API_NAVER, f"/index/{naver_code}/basic")
        try:
            res = requests.get(url, headers=HEADERS, timeout=10)
            if res.status_code == 200:
                data = res.json()
                close_price = str(data.get("closePrice", "")).strip()
                if close_price:
                    ratio = extract_signed_ratio(data)
                    raw_diff = parse_float(data.get("compareToPreviousClosePrice"), 0.0)
                    if ratio < 0:
                        raw_diff = -abs(raw_diff)
                        direction = "down"
                        diff_str = f"{raw_diff:,.2f}p"
                    elif ratio > 0:
                        raw_diff = abs(raw_diff)
                        direction = "up"
                        diff_str = f"+{raw_diff:,.2f}p"
                    else:
                        direction = "flat"
                        diff_str = "0.00p"
                    traded_at = str(data.get("localTradedAt", ""))
                    traded_date = traded_at[:10].replace("-", "") if len(traded_at) >= 10 else ""
                    item = {
                        "name": label,
                        "close": close_price,
                        "change": diff_str,
                        "rate": ratio,
                        "rate_str": fmt_rate(ratio),
                        "direction": direction,
                        "traded_date": traded_date,
                    }
        except Exception as e:
            print(f"네이버 미국 지수 조회 오류({label}): {e}")

        if item is None:
            try:
                item = fetch_yahoo_index(yahoo_code, label)
            except Exception as e:
                print(f"야후 미국 지수 조회 오류({label}): {e}")

        if item is None:
            item = {
                "name": label,
                "close": "-",
                "change": "-",
                "rate": 0.0,
                "rate_str": "-",
                "direction": "flat",
                "traded_date": "",
            }
        results.append(item)

    return results


def detect_exchange(item):
    """종목의 소속 거래소(NASDAQ / NYSE / AMEX) 판별"""
    ex_info = item.get("stockExchangeType")
    ex_name = ""
    if isinstance(ex_info, dict):
        ex_name = f"{ex_info.get('name', '')} {ex_info.get('code', '')}".upper()
    elif isinstance(ex_info, str):
        ex_name = ex_info.upper()
    ex_name += " " + str(item.get("stockExchangeName", "")).upper()

    if "NASDAQ" in ex_name or "NSQ" in ex_name or "NAS" in ex_name:
        return "NASDAQ"
    if "NYSE" in ex_name or "NYS" in ex_name:
        return "NYSE"
    if "AMEX" in ex_name or "AMS" in ex_name or "ASE" in ex_name:
        return "AMEX"

    reuters = str(item.get("reutersCode", "")).upper()
    if reuters.endswith(".O"):
        return "NASDAQ"
    if reuters.endswith(".N"):
        return "NYSE"
    if reuters.endswith(".A"):
        return "AMEX"
    return "OTHER"


def fetch_us_top_stocks():
    """네이버 해외주식 거래대금 상위 API에서 개별주 150종목 + 거래소별 거래대금 비중 수집"""
    stocks = []
    seen = set()
    traded_date = ""
    exchange_totals = {"NASDAQ": 0.0, "NYSE": 0.0, "AMEX": 0.0}

    for page in (1, 2, 3):
        url = mkurl(HOST_API_NAVER, f"/stock/nation/USA/priceTop?page={page}&pageSize=100")
        try:
            res = requests.get(url, headers=HEADERS, timeout=10)
            if res.status_code != 200:
                break
            rows = res.json().get("stocks", [])
            if not rows:
                break

            if not traded_date:
                traded_at = str(rows[0].get("localTradedAt", ""))
                if len(traded_at) >= 10:
                    traded_date = traded_at[:10].replace("-", "")

            for item in rows:
                symbol = str(item.get("symbolCode") or item.get("reutersCode", "").split(".")[0]).strip().upper()
                kor_name = str(item.get("stockName", "")).strip()
                eng_name = str(item.get("stockNameEng", "")).strip()
                if not symbol and not kor_name:
                    continue

                val = parse_us_trading_value(item)
                ex = detect_exchange(item)
                if ex in exchange_totals and val > 0:
                    exchange_totals[ex] += val

                key = symbol or kor_name
                if key in seen:
                    continue

                end_type = str(item.get("stockEndType", "")).lower()
                is_etf_etn = (end_type in ("etf", "etn")) or (end_type != "" and end_type != "stock")
                if is_excluded_us_stock(symbol, kor_name, eng_name, is_etf_etn):
                    continue

                seen.add(key)
                rate = extract_signed_ratio(item)
                stocks.append(
                    {
                        "name": kor_name or eng_name or symbol,
                        "eng_name": eng_name,
                        "symbol": symbol,
                        "exchange": ex,
                        "rate": rate,
                        "rate_str": fmt_rate(rate),
                        "val": val,
                        "val_str": format_usd(val),
                    }
                )
        except Exception as e:
            print(f"미국 거래대금 상위 조회 오류(p{page}): {e}")
            break

    stocks.sort(key=lambda x: x["val"], reverse=True)
    return stocks[:150], exchange_totals, traded_date


def fetch_us_market_news():
    """구글 뉴스 RSS에서 당일 미국 증시 마감 실제 기사 수집"""
    queries = [
        ("뉴욕증시 마감 다우 나스닥", "ko", "KR", "KR:ko"),
        ("미국 증시 마감 특징주", "ko", "KR", "KR:ko"),
        ("US stock market close S&P 500 Nasdaq", "en-US", "US", "US:en"),
    ]
    articles = []
    seen = set()

    for q, hl, gl, ceid in queries:
        encoded = urllib.parse.quote(q)
        rss_url = mkurl(HOST_GNEWS, f"/rss/search?q={encoded}+when:1d&hl={hl}&gl={gl}&ceid={ceid}")
        try:
            feed = feedparser.parse(rss_url)
            for entry in feed.entries[:6]:
                title = str(getattr(entry, "title", "")).strip()
                link = str(getattr(entry, "link", "")).strip()
                if title and title not in seen:
                    seen.add(title)
                    articles.append({"title": title, "link": link})
        except Exception as e:
            print(f"미국 뉴스 RSS 조회 오류({q}): {e}")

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


def generate_us_analysis_with_gemini(
    indices,
    top5_val,
    top5_up,
    top5_down,
    strong_us_stocks,
    mega_pct,
    mega_desc,
    articles,
):
    """실제 뉴스 헤드라인과 검증된 종목 데이터만으로 리드 + Top5 테마 + 강세 테마 3곳 + 내러티브 Top3 + 의견 생성"""
    client = genai.Client(api_key=GEMINI_API_KEY)

    payload = {
        "indices": [{"name": i["name"], "close": i["close"], "rate": i["rate_str"]} for i in indices],
        "mega_cap_share_pct": round(mega_pct, 1),
        "mega_cap_interpretation": mega_desc,
        "top5_trading_value": [
            {"symbol": s["symbol"], "name": s["name"], "eng_name": s["eng_name"], "rate": s["rate_str"], "val": s["val_str"]}
            for s in top5_val
        ],
        "top5_gainers": [{"symbol": s["symbol"], "name": s["name"], "rate": s["rate_str"], "val": s["val_str"]} for s in top5_up],
        "top5_losers": [{"symbol": s["symbol"], "name": s["name"], "rate": s["rate_str"], "val": s["val_str"]} for s in top5_down],
        "strong_us_candidates": [
            {"symbol": s["symbol"], "name": s["name"], "eng_name": s["eng_name"], "rate_str": s["rate_str"], "val_str": s["val_str"]}
            for s in strong_us_stocks[:50]
        ],
        "news_headlines": [a["title"] for a in articles],
    }

    prompt = f"""
당신은 미국 증시 마감 시황 애널리스트입니다.
아래 [검증된 당일 데이터]만 사용해 미국 증시 장마감 브리핑 JSON을 작성해 주세요.

[절대 규칙 - 허위 정보 금지]
1. narratives(정확히 3개)는 반드시 news_headlines에 실제로 등장한 사건·지표·이슈만 근거로 간결한 한국어 1문장씩 작성하세요. 헤드라인에 없는 수치나 사건을 지어내지 마세요.
2. themes는 top5_trading_value에 있는 5개 종목의 symbol을 키로, 각 기업의 핵심 산업/테마를 1~2단어 한국어로 간결하게 매핑하세요. (예: "AI 반도체", "메모리/HBM", "빅테크", "전기차·자율주행", "클라우드·AI", "우주항공", "바이오")
3. strong_themes(오늘 강했던 미국 핵심 테마 3곳)는 strong_us_candidates에 실제로 존재하는 종목만 묶어 3개 테마로 정리하세요.
   - 각 테마의 stocks 배열에는 반드시 strong_us_candidates에 있는 종목만 3~5개 담고, 입력된 symbol, name, rate_str, val_str을 정확히 그대로 유지하세요.
   - 거래대금·등락률 기준 핵심 주도주 1개를 첫 번째에 배치하고 is_leader: true로 지정하세요.
4. opinions(3건)는 입력된 지수·메가캡 집중도·뉴스 팩트에 근거한 객관적 시황 해석과 단기 체크포인트만 작성하세요.
5. 문자열 내부에 큰따옴표(") 대신 작은따옴표(')를 사용하세요.

[출력 JSON 형식]
{{
  "deck": "당일 미국 증시 마감 핵심을 1~2문장으로 요약한 리드 문장",
  "themes": {{
    "NVDA": "AI 반도체",
    "MU": "메모리/HBM"
  }},
  "narratives": [
    "오늘 시장을 움직인 핵심 내러티브 1 (1문장)",
    "오늘 시장을 움직인 핵심 내러티브 2 (1문장)",
    "오늘 시장을 움직인 핵심 내러티브 3 (1문장)"
  ],
  "strong_themes": [
    {{
      "name": "테마명 (예: AI 반도체·인프라, 우주항공·방산, 바이오·헬스케어 등)",
      "reason": "2~3문장 상승 배경 (입력된 뉴스·종목 사실 기반)",
      "stocks": [
        {{"symbol": "AVGO", "name": "브로드컴", "rate_str": "+4.12%", "val_str": "$3.82B", "is_leader": true}}
      ]
    }}
  ],
  "opinions": [
    {{
      "title": "지수·섹터 흐름 해석",
      "body": "입력된 지수·종목 팩트에 기반한 해석 (2~3문장)"
    }},
    {{
      "title": "수급·메가캡 집중도 평가",
      "body": "거래소 비중과 메가캡 집중도 수치에 기반한 해석 (2~3문장)"
    }},
    {{
      "title": "한국 증시 연동 및 단기 체크포인트",
      "body": "다음 거래일 한국 증시 개장 시 주목해야 할 핵심 섹터와 변수 (2~3문장)"
    }}
  ]
}}

[검증된 당일 데이터]
{json.dumps(payload, ensure_ascii=False, indent=2)}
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
                print(f"Gemini 미국 시황 분석 요청 중... ({model_name}, {attempt}/2)")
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

    raise RuntimeError(f"Gemini 미국 시황 분석 실패: {last_err}")


def classify_market_tone(indices):
    rates = [i["rate"] for i in indices if i["close"] != "-"]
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


def render_us_briefing_html(
    date_header,
    tone,
    updated_str,
    indices,
    ex_pcts,
    mega_pct,
    mega_desc,
    top5_val,
    top5_up,
    top5_down,
    theme_map,
    stock_val_lookup,
    analysis,
    articles,
):
    deck = html.escape(str(analysis.get("deck", "")))
    narratives = [str(n).strip() for n in (analysis.get("narratives") or [])[:3] if str(n).strip()]
    narrative_lis = "".join(f"<li>{html.escape(n)}</li>" for n in narratives) or "<li>확인된 주요 마감 기사가 부족합니다.</li>"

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

    top5_rows = []
    for rank, s in enumerate(top5_val, 1):
        theme = str(theme_map.get(s["symbol"], "-")).strip() or "-"
        r_cls = "up" if s["rate"] > 0 else ("down" if s["rate"] < 0 else "flat")
        top5_rows.append(
            f"""
            <tr>
              <td class="mono">{rank}</td>
              <td class="stock-cell">{html.escape(s['name'])} <span class="ticker">{html.escape(s['symbol'])}</span></td>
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
              <span class="limit-name">{html.escape(s['name'])}<span class="limit-mkt">{html.escape(s['symbol'])}</span></span>
              <span class="limit-right"><span class="limit-pct {cls}">{html.escape(s['rate_str'])}</span><span class="limit-val">{html.escape(s.get('val_str', '-'))}</span></span>
            </li>
            """
            for s in items
        )
        return f'<ol class="limit-list">{lis}</ol>'

    strong_themes_html = []
    for t_idx, theme in enumerate((analysis.get("strong_themes") or [])[:3], 1):
        t_name = html.escape(str(theme.get("name", "")))
        t_reason = html.escape(str(theme.get("reason", "")))
        st_lis = []
        for s_idx, st in enumerate((theme.get("stocks") or [])[:5]):
            sym = str(st.get("symbol", "")).strip().upper()
            raw_name = str(st.get("name", "")).strip() or sym
            s_rate = html.escape(str(st.get("rate_str", "")))
            s_val = html.escape(str(stock_val_lookup.get(sym) or stock_val_lookup.get(raw_name) or st.get("val_str") or "-"))
            is_leader = bool(st.get("is_leader")) or s_idx == 0
            cls_attr = ' class="leader"' if is_leader else ""
            star = " ★" if is_leader else ""
            sym_span = f'<span class="limit-mkt">{html.escape(sym)}</span>' if sym else ""
            st_lis.append(
                f'<li{cls_attr}><span class="stock-name">{html.escape(raw_name)}{sym_span}{star}</span>'
                f'<span class="stock-meta"><span class="stock-chg">{s_rate}</span><span class="stock-val">{s_val}</span></span></li>'
            )
        strong_themes_html.append(
            f"""
            <div class="theme-col">
              <div class="theme-rank">{t_idx:02d}</div>
              <h3>{t_name}</h3>
              <p class="theme-desc">{t_reason}</p>
              <ul class="stock-list">{''.join(st_lis)}</ul>
            </div>
            """
        )

    strong_themes_section = ""
    if strong_themes_html:
        strong_themes_section = f"""
    <section class="col-full sec-s">
      <h2>오늘 강했던 미국 핵심 테마</h2>
      <div class="themes-grid">{''.join(strong_themes_html)}</div>
      <p class="table-note">★ 표시는 각 테마 핵심 주도주이며, 거래대금 상위 150개 개별주(ETF·ETN·동전주 제외) 중 강세 종목을 기준으로 정리했습니다.</p>
    </section>
        """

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
        for a in articles[:6]
        if a.get("link", "").startswith("http")
    )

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
  <title>미국 증시 장마감 시황 브리핑 · {html.escape(date_header)}</title>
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
      --accent-text: #991B1B;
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
    h1 {{ margin: 0; font-size: clamp(30px, 4vw, 46px); font-weight: 900; line-height: 1.15; letter-spacing: -0.025em; }}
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
      letter-spacing: -0.02em; color: var(--ink); padding-top: 14px; border-top: 2px solid var(--ink);
    }}
    h3 {{ margin: 0 0 8px; font-size: 18px; font-weight: 800; line-height: 1.3; color: var(--ink); }}
    .two-col {{ display: grid; grid-template-columns: repeat(12, minmax(0, 1fr)); column-gap: 36px; row-gap: 36px; align-items: start; }}
    .span-7 {{ grid-column: span 7; }}
    .span-5 {{ grid-column: span 5; }}
    .span-6 {{ grid-column: span 6; }}
    .narrative-list {{ list-style: none; margin: 0; padding: 0; counter-reset: nar; }}
    .narrative-list li {{
      counter-increment: nar; position: relative; padding: 14px 0 14px 34px;
      border-bottom: 1px solid var(--hair); font-size: 15px; font-weight: 500; color: var(--ink);
    }}
    .narrative-list li::before {{
      content: "0" counter(nar); position: absolute; left: 0; top: 14px;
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
    thead th {{ font-size: 13px; font-weight: 700; color: var(--mute); text-align: left; padding: 10px 12px; border-bottom: 2px solid var(--ink); white-space: nowrap; }}
    thead th:nth-child(4), thead th:nth-child(5) {{ text-align: right; }}
    tbody td {{ padding: 13px 12px; border-bottom: 1px solid var(--hair); vertical-align: middle; }}
    tbody td:nth-child(4), tbody td:nth-child(5) {{ text-align: right; white-space: nowrap; }}
    .stock-cell {{ font-weight: 700; color: var(--ink); }}
    .ticker {{ font-family: 'IBM Plex Mono', monospace; font-size: 12px; font-weight: 600; color: var(--mute); margin-left: 6px; }}
    .theme-pill {{
      display: inline-block; padding: 3px 10px; border-radius: 999px;
      background: #F1F5F9; color: #0F172A; font-size: 13px; font-weight: 700; white-space: nowrap;
    }}
    .limit-list {{ list-style: none; margin: 0; padding: 0; counter-reset: limit-cnt; }}
    .limit-list li {{ counter-increment: limit-cnt; position: relative; display: flex; justify-content: space-between; align-items: baseline; gap: 10px; padding: 11px 0 11px 26px; border-bottom: 1px solid var(--hair); font-size: 15px; }}
    .limit-list li::before {{ content: counter(limit-cnt); position: absolute; left: 0; top: 11px; font-family: 'IBM Plex Mono', monospace; font-size: 13px; font-weight: 600; color: var(--mute); }}
    .limit-name {{ font-weight: 700; color: var(--ink); }}
    .limit-mkt {{ font-family: 'IBM Plex Mono', monospace; font-size: 12px; font-weight: 500; color: var(--mute); margin-left: 6px; }}
    .limit-right {{ display: inline-flex; align-items: baseline; gap: 8px; white-space: nowrap; }}
    .limit-pct {{ font-family: 'IBM Plex Mono', monospace; font-size: 15px; font-weight: 700; }}
    .limit-val {{ font-family: 'IBM Plex Mono', monospace; font-size: 12.5px; color: var(--mute); }}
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
    .stock-val {{ font-family: 'IBM Plex Mono', monospace; font-size: 12px; color: var(--mute); min-width: 54px; text-align: right; }}
    .table-note {{ margin: 10px 0 0; font-size: 13px; color: var(--mute); }}
    .opinion-grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); column-gap: 32px; row-gap: 24px; }}
    .opinion-item {{ padding-top: 14px; border-top: 1px solid var(--hair); }}
    .opinion-item p {{ margin: 0; font-size: 15px; line-height: 1.65; color: var(--ink2); }}
    .sources-list {{ margin: 0; padding-left: 20px; font-size: 14px; color: var(--ink2); }}
    .sources-list li {{ margin-bottom: 6px; }}
    .sources-list a {{ color: var(--accent-2-text); text-decoration: underline; text-underline-offset: 2px; }}
    .disclaimer {{ margin-top: 32px; padding-top: 16px; border-top: 1px solid var(--hair); font-size: 13px; color: var(--mute); }}
    @media screen and (max-width: 860px) {{
      .span-7, .span-5, .span-6 {{ grid-column: 1 / -1; }}
      .indices-strip, .opinion-grid {{ grid-template-columns: 1fr; }}
      .theme-desc {{ min-height: auto; }}
    }}
  </style>
</head>
<body>
  <main>
    <header class="hero-band">
      <div class="hero-nav">
        <a class="home-back" href="index.html#us">← 메인 대시보드</a>
        <span class="updated-meta">자동 업데이트: {html.escape(updated_str)} KST</span>
      </div>
      <div class="hero-top">
        <h1>미국 증시 <span class="hl-gold">장마감</span> 시황 브리핑</h1>
        <div class="hero-date">{html.escape(date_header)}<span class="tone-badge">{html.escape(tone)}</span></div>
      </div>
      <p class="deck">{deck}</p>
    </header>

    <section class="col-full sec-s">
      <h2>주요 지수 마감 현황</h2>
      <div class="indices-strip">{''.join(indices_html)}</div>
    </section>

    <section class="col-full sec-s">
      <div class="two-col">
        <div class="span-7">
          <h2>오늘 시장을 움직인 내러티브 Top 3</h2>
          <ol class="narrative-list">{narrative_lis}</ol>
        </div>
        <div class="span-5">
          <h2>거래소 비중 &amp; 메가캡 집중도</h2>
          <div class="bar-row">
            <div class="bar-head"><span>NASDAQ</span><span class="mono">{ex_pcts['NASDAQ']:.1f}%</span></div>
            <div class="bar-track"><div class="bar-fill" style="width:{min(ex_pcts['NASDAQ'], 100):.1f}%"></div></div>
          </div>
          <div class="bar-row">
            <div class="bar-head"><span>NYSE</span><span class="mono">{ex_pcts['NYSE']:.1f}%</span></div>
            <div class="bar-track"><div class="bar-fill" style="width:{min(ex_pcts['NYSE'], 100):.1f}%"></div></div>
          </div>
          <div class="bar-row">
            <div class="bar-head"><span>AMEX</span><span class="mono">{ex_pcts['AMEX']:.1f}%</span></div>
            <div class="bar-track"><div class="bar-fill" style="width:{min(ex_pcts['AMEX'], 100):.1f}%"></div></div>
          </div>
          <div class="mega-box">
            <div class="bar-head"><span>메가캡 그룹 거래대금 비중</span><span class="mono">{mega_pct:.1f}%</span></div>
            <div class="bar-track"><div class="bar-fill mega" style="width:{min(mega_pct, 100):.1f}%"></div></div>
            <p class="mega-desc">해석: <strong>{html.escape(mega_desc)}</strong> (상위 100개 개별주 거래대금 기준)</p>
          </div>
        </div>
      </div>
    </section>

    {strong_themes_section}

    <section class="col-full sec-s">
      <h2>상위 거래대금 Top 5 (핵심 테마)</h2>
      <div class="table-wrap">
        <table>
          <thead>
            <tr><th>#</th><th>종목명 (티커)</th><th>핵심 테마</th><th>거래대금</th><th>등락률</th></tr>
          </thead>
          <tbody>{''.join(top5_rows)}</tbody>
        </table>
      </div>
      <p class="table-note">ETF·ETN 제외, 네이버 해외주식 당일 정규장 마감 거래대금 상위 기준</p>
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
        timeout=15,
    )


def notify_failure(err):
    """자동 업데이트 실패 시 텔레그램으로 즉시 오류 알림 발송"""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    actions_url = mkurl(HOST_GH_WEB, f"/{GITHUB_USER}/{GITHUB_REPO}/actions")
    msg = (
        f"🚨 [미국 증시 장마감 브리핑] 자동 업데이트 실패\n"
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
    now_kst = datetime.now()
    expected_us_date = (now_kst - timedelta(days=1)).strftime("%Y%m%d")
    is_force = "--force" in sys.argv

    print("미국 증시 마감 팩트 데이터 수집 시작...")
    indices = fetch_us_indices()
    if all(i["close"] == "-" for i in indices):
        raise RuntimeError("다우·S&P500·나스닥 지수 데이터를 모두 불러오지 못해 덮어쓰기를 중단했습니다.")

    stocks_all, exchange_totals, stock_traded_date = fetch_us_top_stocks()
    if not stocks_all:
        raise RuntimeError("미국 거래대금 상위 종목 데이터를 불러오지 못해 덮어쓰기를 중단했습니다.")

    traded_date = stock_traded_date or next((i["traded_date"] for i in indices if i["traded_date"]), "")
    if not is_force and traded_date and traded_date != expected_us_date:
        print(f"[{expected_us_date}] 미국 증시 휴장일입니다. (최근 거래일: {traded_date}) → 업데이트 생략")
        return

    kr_date_mmdd = now_kst.strftime("%m/%d")
    if len(traded_date) == 8:
        us_dt = datetime.strptime(traded_date, "%Y%m%d")
        us_date_mmdd = us_dt.strftime("%m/%d")
    else:
        us_date_mmdd = (now_kst - timedelta(days=1)).strftime("%m/%d")

    date_header = f"{kr_date_mmdd} ({us_date_mmdd} 현지)"
    updated_str = now_kst.strftime("%Y-%m-%d %H:%M")
    tone = classify_market_tone(indices)

    ex_sum = sum(exchange_totals.values())
    if ex_sum > 0:
        ex_pcts = {k: (v / ex_sum * 100.0) for k, v in exchange_totals.items()}
    else:
        ex_pcts = {"NASDAQ": 0.0, "NYSE": 0.0, "AMEX": 0.0}

    stocks = stocks_all[:100]
    top5_val = stocks[:5]
    top5_up = sorted([s for s in stocks if s["rate"] > 0], key=lambda x: x["rate"], reverse=True)[:5]
    top5_down = sorted([s for s in stocks if s["rate"] < 0], key=lambda x: x["rate"])[:5]

    strong_us_stocks = [s for s in stocks_all if s["rate"] >= 2.0]
    if len(strong_us_stocks) < 10:
        strong_us_stocks = sorted([s for s in stocks_all if s["rate"] > 0], key=lambda x: x["rate"], reverse=True)[:30]

    stock_val_lookup = {}
    for s in stocks_all:
        if s.get("symbol") and s.get("val_str"):
            stock_val_lookup[s["symbol"]] = s["val_str"]
        if s.get("name") and s.get("val_str"):
            stock_val_lookup[s["name"]] = s["val_str"]

    total_val = sum(s["val"] for s in stocks if s["val"] > 0)
    mega_val = sum(s["val"] for s in stocks if s["symbol"] in MEGA_CAP_TICKERS and s["val"] > 0)
    mega_pct = (mega_val / total_val * 100.0) if total_val > 0 else 0.0
    if mega_pct < 22.0:
        mega_desc = "메가캡 쏠림 낮음 (종목 전반 분산)"
    elif mega_pct < 35.0:
        mega_desc = "메가캡 쏠림 보통"
    else:
        mega_desc = "메가캡 쏠림 높음 (초대형주 집중)"

    articles = fetch_us_market_news()
    analysis = generate_us_analysis_with_gemini(
        indices, top5_val, top5_up, top5_down, strong_us_stocks, mega_pct, mega_desc, articles
    )
    theme_map = analysis.get("themes") or {}

    html_doc = render_us_briefing_html(
        date_header,
        tone,
        updated_str,
        indices,
        ex_pcts,
        mega_pct,
        mega_desc,
        top5_val,
        top5_up,
        top5_down,
        theme_map,
        stock_val_lookup,
        analysis,
        articles,
    )

    os.makedirs(SAVE_DIR, exist_ok=True)
    local_path = os.path.join(SAVE_DIR, TARGET_REPO_PATH)
    with open(local_path, "w", encoding="utf-8") as f:
        f.write(html_doc)
    print(f"로컬 저장 완료: {local_path}")

    upload_overwrite_github(
        TARGET_REPO_PATH,
        html_doc,
        f"Update US close briefing ({date_header})",
    )

    page_url = mkurl([GITHUB_USER.lower(), "github", "io"], f"/{GITHUB_REPO}/{TARGET_REPO_PATH}")
    send_telegram(f"✅ 미국 증시 장마감 브리핑 업데이트 완료 ({date_header})\n{page_url}")
    print("미국 증시 장마감 웹페이지 업데이트 완료!")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        notify_failure(exc)
        raise
