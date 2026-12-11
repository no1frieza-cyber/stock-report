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

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}

EXCLUDED_KEYWORDS = ("ETF", "ETN", "인버스", "곱버스")
ETF_BRANDS = (
    "KODEX", "TIGER", "RISE", "ACE", "SOL", "HANARO", "PLUS",
    "KIWOOM", "KOSEF", "KBSTAR", "ARIRANG", "TIMEFOLIO", "WON",
    "1Q", "KOACT", "BNK", "UNICORN", "FOCUS", "TRUSTON", "VITA",
    "HK", "마이티", "히어로즈", "에셋플러스", "파워", "마이다스",
    "TREX", "KINDEX", "SMART",
)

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
    """네이버 모바일 지수 API에서 코스피/코스닥 종가·등락률·등락폭 조회"""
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


def fetch_kospi200_futures():
    """네이버 증권 선물 페이지에서 코스피200 선물 종가·등락률·투자자별 수급 파싱"""
    fut_index = {
        "name": "선물지수 (코스피200)",
        "close": "-",
        "change": "-",
        "rate": 0.0,
        "rate_str": "-",
        "direction": "flat",
    }
    fut_flow = {"personal": None, "foreign": None, "institution": None}

    url = mkurl(HOST_FIN_NAVER, f"{SISE_PATH}?code=FUT")
    try:
        res = requests.get(url, headers=HEADERS, timeout=10)
        if res.status_code != 200:
            return fut_index, fut_flow
        raw = res.content
        text = raw.decode("cp949", errors="ignore")
        if "코스피200" not in text and "선물" not in text:
            text = raw.decode("utf-8", errors="ignore")

        m_val = re.search(r'id="now_value"[^>]*>([\d,\.]+)<', text)
        m_chg = re.search(r'id="change_value_and_rate"[^>]*>(.*?)</span>', text, re.DOTALL)
        if m_val:
            fut_index["close"] = m_val.group(1).strip()
        if m_chg:
            clean_chg = re.sub(r"<[^>]+>", " ", m_chg.group(1))
            clean_chg = re.sub(r"\s+", " ", clean_chg).strip()
            nums = re.findall(r"([+-]?\d+(?:\.\d+)?)", clean_chg)
            if len(nums) >= 2:
                pts = parse_float(nums[0])
                pct = parse_float(nums[1])
                is_down = "하락" in clean_chg or "-" in clean_chg
                if is_down:
                    pts, pct = -abs(pts), -abs(pct)
                    fut_index["direction"] = "down"
                    fut_index["change"] = f"{pts:,.2f}p"
                    fut_index["rate_str"] = f"{pct:.2f}%"
                elif pct > 0:
                    fut_index["direction"] = "up"
                    fut_index["change"] = f"+{pts:,.2f}p"
                    fut_index["rate_str"] = f"+{pct:.2f}%"
                else:
                    fut_index["direction"] = "flat"
                    fut_index["change"] = "0.00p"
                    fut_index["rate_str"] = "0.00%"
                fut_index["rate"] = pct

        for label, key in (("개인", "personal"), ("외국인", "foreign"), ("기관", "institution")):
            m_flow = re.search(rf"{label}\s*</dt>\s*<dd[^>]*>\s*<span[^>]*>([+-]?[\d,]+)억", text)
            if m_flow:
                fut_flow[key] = parse_int(m_flow.group(1))
    except Exception as e:
        print(f"선물 조회 오류: {e}")

    return fut_index, fut_flow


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

    # 폴백: 네이버 PC 지수 페이지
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


def fetch_limit_up_stocks():
    """네이버 모바일 상승률 상위 API에서 당일 실제 상한가 종목(코스피·코스닥) 수집"""
    limit_ups = []
    seen = set()

    for market, mkt_label in (("KOSPI", "코스피"), ("KOSDAQ", "코스닥")):
        url = mkurl(HOST_M_NAVER, f"/api/stocks/up/{market}?page=1&pageSize=40")
        try:
            res = requests.get(url, headers=HEADERS, timeout=10)
            if res.status_code != 200:
                continue
            for item in res.json().get("stocks", []):
                name = str(item.get("stockName", "")).strip()
                code = str(item.get("itemCode", "")).strip()
                if not name or code in seen:
                    continue
                comp_code = str((item.get("compareToPreviousPrice") or {}).get("code", ""))
                ratio = parse_float(item.get("fluctuationsRatio"), 0.0)
                if comp_code == "1" or ratio >= 29.5:
                    seen.add(code)
                    limit_ups.append(
                        {
                            "name": name,
                            "code": code,
                            "market": mkt_label,
                            "rate": ratio,
                            "rate_str": f"+{ratio:.2f}%",
                            "close": str(item.get("closePrice", "-")).strip(),
                        }
                    )
        except Exception as e:
            print(f"상한가 조회 오류({market}): {e}")

    limit_ups.sort(key=lambda x: x["rate"], reverse=True)
    return limit_ups


def fetch_strong_krx_stocks(min_rate=5.0):
    """KRX 거래대금 상위 100위(ETF/ETN 제외) 중 상승률 5% 이상 강세 종목 수집"""
    stocks = []
    seen = set()

    for start_idx in (0, 100):
        url = mkurl(
            HOST_STK_NAVER,
            f"/api/domestic/market/stock/default"
            f"?tradeType=KRX&marketType=ALL&orderType=priceTop&startIdx={start_idx}&pageSize=100",
        )
        try:
            res = requests.get(url, headers=HEADERS, timeout=10)
            if res.status_code != 200:
                break
            rows = res.json()
            if not isinstance(rows, list) or not rows:
                break
            for row in rows:
                name = str(row.get("itemname", "")).strip()
                code = str(row.get("itemcode", "")).strip()
                if not name or code in seen:
                    continue
                stock_type = str(row.get("type", "")).upper()
                is_etf = (stock_type in ("EF", "EN", "ETF", "ETN")) or bool(row.get("etfType"))
                if is_excluded_stock(name, is_etf):
                    continue
                seen.add(code)
                rate = parse_float(row.get("prevChangeRate"), 0.0)
                if rate >= min_rate:
                    stocks.append(
                        {
                            "name": name,
                            "code": code,
                            "rate": rate,
                            "rate_str": f"+{rate:.2f}%",
                            "trade_amount_eok": round(parse_int(row.get("tradeAmount")) / 100_000_000),
                        }
                    )
                if len(seen) >= 120:
                    break
        except Exception as e:
            print(f"강세 종목 조회 오류: {e}")
            break

    stocks.sort(key=lambda x: x["trade_amount_eok"], reverse=True)
    return stocks[:35]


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


def generate_briefing_with_gemini(traded_date_fmt, indices, flows, limit_ups, strong_stocks, news_articles):
    """교차 검증된 실제 데이터만 입력해 팩트 엄수 요약 + 사실 기반 의견 JSON 생성"""
    client = genai.Client(api_key=GEMINI_API_KEY)

    payload_summary = {
        "date": traded_date_fmt,
        "indices": indices,
        "investor_flow_eok_krw": flows,
        "limit_up_stocks": limit_ups,
        "strong_stocks_top_krx": strong_stocks,
        "today_news_headlines": news_articles,
    }

    prompt = f"""
당신은 한국 증시 장마감 시황 애널리스트입니다.
아래 [검증된 당일 데이터]만 사용해 한국 증시 장마감 브리핑 JSON을 작성해 주세요.

[절대 규칙 - 허위 정보 금지]
1. 입력 데이터에 없는 종목명, 등락률, 수치, 뉴스 사건을 절대로 지어내지 마세요.
2. themes(강했던 테마 최대 5곳)의 stocks 배열에는 반드시 입력된 limit_up_stocks 또는 strong_stocks_top_krx에 존재하는 종목명과 정확한 rate_str만 넣으세요.
3. key_news(최대 4건)는 반드시 today_news_headlines에 있는 실제 기사 내용만 간결하게 요약하세요.
4. opinions(사실 기반 시황 의견 & 체크포인트 3건)는 입력된 지수·수급·뉴스 팩트에 근거한 객관적 해석과 단기 체크포인트만 작성하세요.
5. 모든 문자열 내부에 큰따옴표(") 대신 작은따옴표(')를 사용하세요.

[출력 JSON 형식]
{{
  "deck": "당일 장마감 핵심을 1~2문장으로 요약한 리드 문장",
  "overview_bullets": [
    "코스피·코스닥 마감 등락률 및 흐름 요약 1줄",
    "당일 강세 테마·업종 흐름 요약 1줄",
    "상한가 개수 및 주요 특징주·수급 포인트 1줄"
  ],
  "key_news": [
    "실제 기사 기반 핵심 헤드라인 요약 1",
    "실제 기사 기반 핵심 헤드라인 요약 2",
    "실제 기사 기반 핵심 헤드라인 요약 3",
    "실제 기사 기반 핵심 헤드라인 요약 4"
  ],
  "themes": [
    {{
      "name": "테마명",
      "reason": "1~2줄 상승 배경 (입력된 뉴스·종목 사실 기반)",
      "stocks": [
        {{"name": "종목명", "rate_str": "+24.70%", "is_leader": true}}
      ]
    }}
  ],
  "opinions": [
    {{
      "title": "의견 소제목 1",
      "body": "수급·지수·뉴스 팩트에 기반한 해석 (2~3문장)"
    }},
    {{
      "title": "의견 소제목 2",
      "body": "장중 흐름 또는 업종 차별화에 대한 해석 (2~3문장)"
    }},
    {{
      "title": "단기 체크포인트",
      "body": "향후 주목해야 할 핵심 변수 (2~3문장)"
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


def render_briefing_html(traded_date_fmt, updated_str, indices, flows, limit_ups, analysis, news_articles):
    deck = html.escape(str(analysis.get("deck", "")))

    overview_lis = "".join(
        f"<li>{html.escape(str(b))}</li>" for b in analysis.get("overview_bullets", [])[:3]
    )
    news_lis = "".join(
        f"<li>{html.escape(str(n))}</li>" for n in analysis.get("key_news", [])[:4]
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

    if limit_ups:
        limit_lis = "".join(
            f"""
            <li>
              <span class="limit-name">{html.escape(s['name'])}<span class="limit-mkt">{html.escape(s['market'])}</span></span>
              <span class="limit-pct">{html.escape(s['rate_str'])}</span>
            </li>
            """
            for s in limit_ups
        )
        limit_body = f'<ol class="limit-list">{limit_lis}</ol>'
    else:
        limit_body = '<p class="table-note">당일 확인된 상한가 종목이 없습니다.</p>'

    themes_html = []
    for t_idx, theme in enumerate(analysis.get("themes", [])[:5], 1):
        t_name = html.escape(str(theme.get("name", "")))
        t_reason = html.escape(str(theme.get("reason", "")))
        st_lis = []
        for s_idx, st in enumerate(theme.get("stocks", [])[:6]):
            s_name = html.escape(str(st.get("name", "")))
            s_rate = html.escape(str(st.get("rate_str", "")))
            is_leader = bool(st.get("is_leader")) or s_idx == 0
            cls_attr = ' class="leader"' if is_leader else ""
            star = " ★" if is_leader else ""
            st_lis.append(
                f'<li{cls_attr}><span class="stock-name">{s_name}{star}</span><span class="stock-chg">{s_rate}</span></li>'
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
        for op in analysis.get("opinions", [])[:3]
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
    h1 {{ margin: 0; font-size: clamp(32px, 4vw, 48px); font-weight: 900; line-height: 1.15; letter-spacing: -0.025em; text-wrap: pretty; }}
    h1 .hl-gold {{ color: var(--band-gold); }}
    .hero-date {{ font-family: 'IBM Plex Mono', 'Noto Sans KR', monospace; font-size: 16px; font-weight: 600; color: var(--band-gold); white-space: nowrap; }}
    .deck {{ margin: 18px 0 0; max-width: 68ch; font-size: 16px; line-height: 1.65; color: var(--band-mute); }}
    h2 {{
      margin: 0 0 20px; font-size: clamp(22px, 2.2vw, 28px); font-weight: 900; line-height: 1.25;
      letter-spacing: -0.02em; text-wrap: pretty; color: var(--ink); padding-top: 14px; border-top: 2px solid var(--ink);
    }}
    h3 {{ margin: 0 0 8px; font-size: 17px; font-weight: 700; line-height: 1.3; color: var(--ink); }}
    .overview-grid {{ display: grid; grid-template-columns: repeat(12, minmax(0, 1fr)); column-gap: 32px; row-gap: 32px; }}
    .overview-col {{ grid-column: span 6; }}
    .check-list, .news-list {{ list-style: none; margin: 0; padding: 0; }}
    .check-list li {{ position: relative; padding: 12px 0 12px 26px; border-bottom: 1px solid var(--hair); font-size: 15px; font-weight: 500; }}
    .check-list li::before {{ content: "✓"; position: absolute; left: 0; top: 12px; font-weight: 900; }}
    .news-list li {{ position: relative; padding: 11px 0 11px 20px; border-bottom: 1px solid var(--hair); font-size: 15px; color: var(--ink2); }}
    .news-list li::before {{ content: "▪"; position: absolute; left: 0; top: 11px; color: var(--ink); }}
    .check-list li:last-child, .news-list li:last-child {{ border-bottom: none; }}
    .up {{ color: var(--accent-text); font-weight: 700; }}
    .down {{ color: var(--accent-2-text); font-weight: 700; }}
    .flat {{ color: var(--mute); }}
    .indices-strip {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); column-gap: 32px; row-gap: 24px; }}
    .index-item {{ padding-top: 16px; border-top: 1px solid var(--hair); }}
    .index-name {{ font-size: 14px; font-weight: 700; color: var(--mute); margin-bottom: 6px; }}
    .index-val {{ font-family: 'IBM Plex Mono', monospace; font-size: clamp(30px, 3.4vw, 44px); font-weight: 600; line-height: 1.1; white-space: nowrap; }}
    .index-chg {{ margin-top: 6px; font-family: 'IBM Plex Mono', monospace; font-size: 16px; font-weight: 600; white-space: nowrap; }}
    .index-pts {{ font-size: 14px; font-weight: 400; color: var(--mute); margin-left: 6px; }}
    .flow-limit-grid {{ display: grid; grid-template-columns: repeat(12, minmax(0, 1fr)); column-gap: 36px; row-gap: 40px; align-items: start; }}
    .flow-col {{ grid-column: span 7; }}
    .limit-col {{ grid-column: span 5; }}
    .table-wrap {{ overflow: visible; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 15px; }}
    thead th {{ font-family: 'IBM Plex Mono', 'Noto Sans KR', monospace; font-size: 13px; font-weight: 600; color: var(--mute); text-align: right; padding: 10px; border-bottom: 2px solid var(--ink); white-space: nowrap; }}
    thead th:first-child {{ text-align: left; padding-left: 0; }}
    tbody td {{ padding: 14px 10px; border-bottom: 1px solid var(--hair); text-align: right; font-family: 'IBM Plex Mono', monospace; font-size: 15px; white-space: nowrap; }}
    tbody td:first-child {{ text-align: left; padding-left: 0; font-family: 'Noto Sans KR', sans-serif; font-weight: 700; color: var(--ink); }}
    .table-note {{ margin: 10px 0 0; font-size: 13px; color: var(--mute); }}
    .limit-list {{ list-style: none; margin: 0; padding: 0; counter-reset: limit-cnt; }}
    .limit-list li {{ counter-increment: limit-cnt; position: relative; display: flex; justify-content: space-between; align-items: baseline; gap: 10px; padding: 10px 0 10px 26px; border-bottom: 1px solid var(--hair); font-size: 15px; }}
    .limit-list li::before {{ content: counter(limit-cnt); position: absolute; left: 0; top: 10px; font-family: 'IBM Plex Mono', monospace; font-size: 13px; font-weight: 600; color: var(--mute); }}
    .limit-name {{ font-weight: 700; color: var(--ink); }}
    .limit-mkt {{ font-size: 12px; font-weight: 500; color: var(--mute); margin-left: 6px; }}
    .limit-pct {{ font-family: 'IBM Plex Mono', monospace; font-size: 15px; font-weight: 600; color: var(--accent-text); white-space: nowrap; }}
    figure {{ margin: 0; padding: 0; }}
    .fig-title {{ font-size: 20px; font-weight: 700; line-height: 1.3; margin: 0 0 14px; }}
    figcaption {{ margin-top: 10px; font-size: 13px; color: var(--mute); }}
    .flow-svg .bar-group {{ transition: opacity 0.15s ease; }}
    .flow-svg:hover .bar-group {{ opacity: 0.45; }}
    .flow-svg .bar-group:hover {{ opacity: 1; }}
    .themes-grid {{ display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); column-gap: 24px; row-gap: 36px; }}
    .theme-col {{ padding-top: 14px; border-top: 2px solid var(--ink); }}
    .theme-rank {{ font-family: 'IBM Plex Mono', monospace; font-size: 13px; font-weight: 600; color: var(--mute); margin-bottom: 4px; }}
    .theme-desc {{ margin: 0 0 14px; font-size: 14px; line-height: 1.5; color: var(--ink2); min-height: 4.5em; }}
    .stock-list {{ list-style: none; margin: 0; padding: 0; border-top: 1px solid var(--hair); }}
    .stock-list li {{ display: flex; justify-content: space-between; align-items: baseline; gap: 8px; padding: 8px 0; border-bottom: 1px solid var(--hair); font-size: 14px; }}
    .stock-list li.leader {{ border-bottom: 2px solid var(--accent-text); }}
    .stock-list li.leader .stock-name {{ font-weight: 900; color: var(--ink); }}
    .stock-name {{ font-weight: 500; color: var(--ink2); }}
    .stock-chg {{ font-family: 'IBM Plex Mono', monospace; font-size: 13px; font-weight: 600; color: var(--accent-text); white-space: nowrap; }}
    .opinion-grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); column-gap: 32px; row-gap: 24px; }}
    .opinion-item {{ padding-top: 14px; border-top: 1px solid var(--hair); }}
    .opinion-item p {{ margin: 0; font-size: 15px; line-height: 1.65; color: var(--ink2); }}
    .sources-list {{ margin: 0; padding-left: 20px; font-size: 14px; color: var(--ink2); }}
    .sources-list li {{ margin-bottom: 6px; }}
    .sources-list a {{ color: var(--accent-2-text); text-decoration: underline; text-underline-offset: 2px; }}
    .disclaimer {{ margin-top: 32px; padding-top: 16px; border-top: 1px solid var(--hair); font-size: 13px; color: var(--mute); }}
    @media screen and (max-width: 1100px) {{ .themes-grid {{ grid-template-columns: repeat(3, minmax(0, 1fr)); }} .theme-desc {{ min-height: auto; }} }}
    @media screen and (max-width: 860px) {{ .overview-col, .flow-col, .limit-col {{ grid-column: 1 / -1; }} .indices-strip, .opinion-grid {{ grid-template-columns: 1fr; }} .themes-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }} }}
    @media screen and (max-width: 720px) {{ .table-wrap {{ overflow-x: auto; }} }}
    @media screen and (max-width: 540px) {{ .themes-grid {{ grid-template-columns: 1fr; }} }}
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
        <div class="hero-date">{html.escape(traded_date_fmt)}</div>
      </div>
      <p class="deck">{deck}</p>
    </header>

    <section class="col-full sec-s">
      <div class="overview-grid">
        <div class="overview-col">
          <h2>오늘 시장 한눈에</h2>
          <ul class="check-list">{overview_lis}</ul>
        </div>
        <div class="overview-col">
          <h2>주요 특징뉴스</h2>
          <ul class="news-list">{news_lis}</ul>
        </div>
      </div>
    </section>

    <section class="col-full sec-s">
      <h2>주요 지수 마감 현황</h2>
      <div class="indices-strip">{''.join(indices_html)}</div>
    </section>

    <section class="col-full sec-s">
      <div class="flow-limit-grid">
        <div class="flow-col">
          <h2>투자자별 수급 (단위: 억 원)</h2>
          <div class="table-wrap">
            <table>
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

        <div class="limit-col">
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
      <h2>오늘 강했던 테마</h2>
      <div class="themes-grid">{''.join(themes_html)}</div>
      <p class="table-note">★ 표시는 각 테마 선도주이며, 당일 마감 등락률이 확인된 종목만 수록했습니다.</p>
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

    futures, fut_flow = fetch_kospi200_futures()
    indices = [kospi, kosdaq, futures]

    flows = {
        "kospi": fetch_investor_trend("KOSPI"),
        "kosdaq": fetch_investor_trend("KOSDAQ"),
        "futures": fut_flow,
    }
    limit_ups = fetch_limit_up_stocks()
    strong_stocks = fetch_strong_krx_stocks(min_rate=5.0)
    news_articles = fetch_market_news()

    analysis = generate_briefing_with_gemini(
        traded_date_fmt, indices, flows, limit_ups, strong_stocks, news_articles
    )

    html_doc = render_briefing_html(
        traded_date_fmt, updated_str, indices, flows, limit_ups, analysis, news_articles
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
