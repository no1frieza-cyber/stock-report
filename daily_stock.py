import base64
import html
import json
import os
import re
import sys
import time
import urllib.parse
from collections import defaultdict
from datetime import datetime, timedelta
import feedparser
import requests
from google import genai
from google.genai import types

# ================= [1. 기존 키 3개 (환경변수에서 자동 로드)] =================
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

# ================= [2. GitHub 웹 업로드 정보] =================
GITHUB_USER = "no1frieza-cyber"
GITHUB_REPO = "stock-report"
GITHUB_TOKEN = os.environ.get("MY_GITHUB_TOKEN", "")
# =====================================================================

SAVE_DIR = "/tmp/stock" if os.environ.get("GITHUB_ACTIONS") == "true" else r"C:\stock"

def mkurl(host_parts, path=""):
    """복사 시 채팅 UI의 자동 링크 변환을 방지하기 위해 URL을 동적으로 조립"""
    return "https" + "://" + ".".join(host_parts) + path


HOST_M_NAVER = ["m", "stock", "naver", "com"]
HOST_API_NAVER = ["api", "stock", "naver", "com"]
HOST_STK_NAVER = ["stock", "naver", "com"]
HOST_FIN_NAVER = ["finance", "naver", "com"]
HOST_YAHOO = ["query1", "finance", "yahoo", "com"]
HOST_UPBIT = ["api", "upbit", "com"]
HOST_GNEWS = ["news", "google", "com"]
HOST_TG_API = ["api", "telegram", "org"]
HOST_GH_API = ["api", "github", "com"]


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

US_EXCLUDED_TICKERS = {
    "SPY", "QQQ", "IWM", "DIA", "TQQQ", "SQQQ", "SOXL", "SOXS",
    "TSLL", "TSLS", "NVDL", "NVDS", "MSTU", "MSTX", "CONL", "UVXY",
    "VXX", "TLT", "HYG", "GLD", "SLV", "IBIT", "FBTC", "ARKK",
    "XLF", "XLE", "XLK", "SMH", "BOIL", "KOLD", "LABU", "YANG",
    "YINN", "FXI", "EEM", "VOO", "VTI", "SCHD", "JEPI", "JEPQ",
}
US_EXCLUDED_KEYWORDS = (
    "ETF", "ETN", "PROSHARES", "DIREXION", "GRANITESHARES",
    "YIELDMAX", "DEFIANCE", "ISHARES", "SPDR", "VANGUARD",
    "INVESCO", "2X ", "3X ", "ULTRA ", "INVERSE ", "SHORT ",
    "LEVERAGED", "레버리지", "인버스",
)

THEME_BAR_COLORS = [
    "#2563eb", "#059669", "#7c3aed", "#ea580c",
    "#0891b2", "#db2777", "#d97706", "#4f46e5",
]

SORT_SCRIPT = r"""
<script>
document.addEventListener("DOMContentLoaded", () => {
  const table = document.getElementById("stockTable");
  if (!table) return;
  const tbody = table.querySelector("tbody");
  const headers = table.querySelectorAll("th.sortable");

  function parseKrw(text) {
    const clean = text.replace(/,/g, "").replace(/\s+/g, "");
    if (!clean || clean === "-") return -1;
    let total = 0;
    const jo = clean.match(/(\d+(?:\.\d+)?)조/);
    const eok = clean.match(/(\d+(?:\.\d+)?)억/);
    const man = clean.match(/(\d+(?:\.\d+)?)만/);
    if (jo) total += parseFloat(jo[1]) * 1e12;
    if (eok) total += parseFloat(eok[1]) * 1e8;
    if (man) total += parseFloat(man[1]) * 1e4;
    if (total === 0) {
      const num = parseFloat(clean.replace(/[^0-9.-]/g, ""));
      return isNaN(num) ? -1 : num;
    }
    return total;
  }

  function parseUsd(text) {
    const clean = text.replace(/[,$\s]/g, "").toUpperCase();
    if (!clean || clean === "-") return -1;
    const m = clean.match(/^([0-9.]+)([BMK])?$/);
    if (m) {
      let val = parseFloat(m[1]);
      if (m[2] === "B") val *= 1e9;
      else if (m[2] === "M") val *= 1e6;
      else if (m[2] === "K") val *= 1e3;
      return val;
    }
    const num = parseFloat(clean.replace(/[^0-9.-]/g, ""));
    return isNaN(num) ? -1 : num;
  }

  function parseRank(text) {
    if (!text || text === "-" || text.includes("밖")) return Infinity;
    const m = text.replace(/,/g, "").match(/(\d+)/);
    return m ? parseInt(m[1], 10) : Infinity;
  }

  function parseValue(cellText, type) {
    const text = cellText.trim();
    if (type === "number") {
      const num = parseFloat(text.replace(/[^0-9.-]/g, ""));
      return isNaN(num) ? -Infinity : num;
    }
    if (type === "krw") return parseKrw(text);
    if (type === "usd") return parseUsd(text);
    if (type === "rank") return parseRank(text);
    return text;
  }

  headers.forEach((th) => {
    th.addEventListener("click", () => {
      const colIndex = Array.from(th.parentNode.children).indexOf(th);
      const type = th.dataset.type || "text";
      const currentDir = th.dataset.dir;
      const defaultDir = (type === "number" || type === "krw" || type === "usd") && colIndex !== 0 ? "desc" : "asc";
      const nextDir = currentDir ? (currentDir === "asc" ? "desc" : "asc") : defaultDir;

      headers.forEach((h) => {
        h.removeAttribute("data-dir");
        h.classList.remove("asc", "desc");
      });
      th.dataset.dir = nextDir;
      th.classList.add(nextDir);

      const rows = Array.from(tbody.querySelectorAll("tr"));
      rows.sort((a, b) => {
        const valA = parseValue(a.children[colIndex].textContent, type);
        const valB = parseValue(b.children[colIndex].textContent, type);
        const cmp = type === "text" ? valA.localeCompare(valB, "ko") : valA - valB;
        return nextDir === "asc" ? cmp : -cmp;
      });

      rows.forEach((row) => tbody.appendChild(row));
    });
  });

  // ===== 상단 테마 그래프 클릭 시 하단 목록 필터링 =====
  const themeItems = document.querySelectorAll(".theme-item[data-theme]");
  const resetBtn = document.getElementById("themeResetBtn");
  let activeTheme = null;

  function applyThemeFilter(themeName) {
    activeTheme = activeTheme === themeName ? null : themeName;

    themeItems.forEach((el) => {
      const isMatch = activeTheme !== null && el.dataset.theme === activeTheme;
      el.classList.toggle("active", isMatch);
      el.classList.toggle("dimmed", activeTheme !== null && !isMatch);
    });

    if (resetBtn) {
      resetBtn.style.display = activeTheme ? "inline-block" : "none";
    }

    const rows = tbody.querySelectorAll("tr");
    rows.forEach((row) => {
      const show = !activeTheme || row.dataset.theme === activeTheme;
      row.style.display = show ? "" : "none";
    });
  }

  themeItems.forEach((el) => {
    el.addEventListener("click", () => applyThemeFilter(el.dataset.theme));
    el.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        applyThemeFilter(el.dataset.theme);
      }
    });
  });

  if (resetBtn) {
    resetBtn.addEventListener("click", () => {
      activeTheme = null;
      themeItems.forEach((el) => el.classList.remove("active", "dimmed"));
      resetBtn.style.display = "none";
      tbody.querySelectorAll("tr").forEach((row) => {
        row.style.display = "";
      });
    });
  }
});
</script>
"""

INDEX_SCRIPT = r"""
<script>
document.addEventListener("DOMContentLoaded", () => {
  const tabBtns = document.querySelectorAll(".market-tab");
  const panels = document.querySelectorAll(".market-panel");

  function activateTab(tabName) {
    tabBtns.forEach((btn) => btn.classList.toggle("active", btn.dataset.tab === tabName));
    panels.forEach((panel) => {
      panel.style.display = panel.id === "panel-" + tabName ? "block" : "none";
    });
  }

  tabBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      activateTab(target);
      history.replaceState(null, "", target === "us" ? "#us" : "#kr");
    });
  });

  if (window.location.hash === "#us") {
    activateTab("us");
  } else {
    activateTab("kr");
  }

  // 오늘 날짜만 펼치고 하루 이상 지난 날짜는 자동 접기
  const now = new Date();
  const todayKey =
    now.getFullYear().toString() +
    String(now.getMonth() + 1).padStart(2, "0") +
    String(now.getDate()).padStart(2, "0");
  document.querySelectorAll("details.date-group[data-date]").forEach((group) => {
    group.open = group.dataset.date >= todayKey;
  });

  const krPanel = document.getElementById("panel-kr");
  if (krPanel) {
    const buttons = krPanel.querySelectorAll(".filter-btn");
    const groups = krPanel.querySelectorAll(".date-group");

    buttons.forEach((btn) => {
      btn.addEventListener("click", () => {
        const filter = btn.dataset.filter;
        buttons.forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");

        groups.forEach((group) => {
          const cards = group.querySelectorAll(".report-card");
          let visibleCount = 0;
          cards.forEach((card) => {
            const show = filter === "ALL" || card.dataset.mode === filter;
            card.style.display = show ? "flex" : "none";
            if (show) visibleCount++;
          });
          const countEl = group.querySelector(".date-count");
          if (countEl) countEl.textContent = `(${visibleCount}건)`;
          group.style.display = visibleCount > 0 ? "block" : "none";
        });
      });
    });
  }

  // ===== 수동 갱신 버튼 (GitHub Actions workflow_dispatch) =====
  const TOKEN_KEY = "stock_report_gh_token";
  const controls = document.getElementById("refreshControls");
  const modeSelect = document.getElementById("modeSelect");
  const refreshBtn = document.getElementById("refreshBtn");
  const tokenBtn = document.getElementById("tokenBtn");
  const statusEl = document.getElementById("refreshStatus");

  if (modeSelect) {
    modeSelect.value = "auto";
  }

  function askToken() {
    const current = localStorage.getItem(TOKEN_KEY) || "";
    const input = prompt(
      "GitHub 토큰(github_pat_...)을 입력하세요.\n(이 기기 브라우저에만 저장되며 외부로 노출되지 않습니다. 삭제하려면 빈 칸으로 확인)",
      current
    );
    if (input === null) return null;
    const trimmed = input.trim();
    if (trimmed) {
      localStorage.setItem(TOKEN_KEY, trimmed);
      statusEl.textContent = "🔑 토큰이 이 브라우저에 저장되었습니다.";
      return trimmed;
    } else {
      localStorage.removeItem(TOKEN_KEY);
      statusEl.textContent = "🗑️ 저장된 토큰이 삭제되었습니다.";
      return "";
    }
  }

  if (tokenBtn) {
    tokenBtn.addEventListener("click", askToken);
  }

  if (refreshBtn && controls) {
    refreshBtn.addEventListener("click", async () => {
      let token = localStorage.getItem(TOKEN_KEY);
      if (!token) {
        token = askToken();
        if (!token) return;
      }

      const repo = controls.dataset.repo;
      const prevUpdated = controls.dataset.updated;
      const mode = modeSelect ? modeSelect.value : "auto";

      refreshBtn.disabled = true;
      statusEl.textContent = `⏳ [${mode.toUpperCase()}] 리포트 갱신을 요청하는 중...`;

      try {
        const res = await fetch(
          `${"https" + "://" + ["api", "github", "com"].join(".")}/repos/${repo}/actions/workflows/stock.yml/dispatches`,
          {
            method: "POST",
            headers: {
              "Authorization": `Bearer ${token}`,
              "Accept": "application/vnd.github+json",
              "Content-Type": "application/json",
            },
            body: JSON.stringify({ ref: "main", inputs: { mode: mode } }),
          }
        );

        if (res.status === 401 || res.status === 403) {
          throw new Error("토큰 인증 실패 — 🔑 버튼을 눌러 토큰과 Actions(Read and write) 권한을 확인하세요.");
        }
        if (!res.ok) {
          throw new Error(`요청 실패 (HTTP ${res.status})`);
        }

        statusEl.textContent = "✅ 갱신 시작됨! 리포트 생성 및 배포 중 (약 50~90초 소요)...";

        for (let i = 0; i < 25; i++) {
          await new Promise((r) => setTimeout(r, 6000));
          const pageRes = await fetch(window.location.pathname + "?t=" + Date.now(), {
            cache: "no-store",
          });
          if (pageRes.ok) {
            const text = await pageRes.text();
            const m = text.match(/data-updated="([^"]+)"/);
            if (m && m[1] !== prevUpdated) {
              statusEl.textContent = "🎉 최신 리포트 반영 완료! 화면을 새로고침합니다...";
              setTimeout(() => window.location.reload(), 600);
              return;
            }
          }
        }
        statusEl.textContent = "⚠️ 텔레그램 알림을 확인하거나 잠시 후 직접 새로고침해 주세요.";
      } catch (e) {
        statusEl.textContent = "❌ 오류: " + e.message;
      }
      refreshBtn.disabled = false;
    });
  }
});
</script>
"""


def get_home_url():
    if not GITHUB_USER or "여기에_" in GITHUB_USER:
        return ""
    return mkurl([GITHUB_USER.lower(), "github", "io"], f"/{GITHUB_REPO}/")


def is_excluded_stock(name, is_etf_etn=False):
    if is_etf_etn:
        return True

    upper_name = str(name).upper().strip()
    if any(kw in upper_name for kw in EXCLUDED_KEYWORDS):
        return True
    if any(upper_name.startswith(f"{brand} ") for brand in ETF_BRANDS):
        return True

    return False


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


def parse_float(val, default=0.0):
    try:
        return float(str(val).replace(",", "").replace("%", "").strip())
    except (ValueError, TypeError):
        return default


def parse_int(val, default=0):
    if val is None or str(val).strip() == "":
        return default
    try:
        return int(float(str(val).replace(",", "").strip()))
    except (ValueError, TypeError):
        return default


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


def format_krw(val_krw):
    """원 단위 정수를 네이버 증권 기준 억/조 단위로 반올림 표기"""
    if val_krw <= 0:
        return "-"
    eok = round(val_krw / 100_000_000)
    if eok >= 10_000:
        jo = eok // 10_000
        rem_eok = eok % 10_000
        return f"{jo:,}조 {rem_eok:,}억원" if rem_eok else f"{jo:,}조원"
    if eok >= 1:
        return f"{eok:,}억원"
    man = round(val_krw / 10_000)
    return f"{man:,}만원"


def format_usd(val_usd):
    """달러 단위 금액을 $B / $M / $K 형식으로 표기"""
    if val_usd <= 0:
        return "-"
    if val_usd >= 1_000_000_000:
        return f"${val_usd / 1_000_000_000:,.2f}B"
    if val_usd >= 1_000_000:
        return f"${val_usd / 1_000_000:,.1f}M"
    if val_usd >= 1_000:
        return f"${val_usd / 1_000:,.1f}K"
    return f"${round(val_usd):,}"


_KR_MCAP_CACHE = None


def _get_kr_mcap_fallback_map():
    """예비용: 네이버 모바일 시가총액 순위 API(KOSPI/KOSDAQ 각 상위 500위) 캐시"""
    global _KR_MCAP_CACHE
    if _KR_MCAP_CACHE is not None:
        return _KR_MCAP_CACHE

    ranks = {}
    for market, label in (("KOSPI", "코스피"), ("KOSDAQ", "코스닥")):
        rank_num = 0
        for page in range(1, 6):
            url = mkurl(HOST_M_NAVER, f"/api/stocks/marketValue/{market}?page={page}&pageSize=100")
            try:
                res = requests.get(url, headers=HEADERS, timeout=10)
                if res.status_code != 200:
                    break
                rows = res.json().get("stocks", [])
                if not rows:
                    break
                for item in rows:
                    code = str(item.get("itemCode", "")).strip()
                    rank_num += 1
                    if code and code not in ranks:
                        ranks[code] = f"{label} {rank_num}위"
            except Exception:
                break

    _KR_MCAP_CACHE = ranks
    return ranks


def fetch_kr_market_cap_rank(code):
    """네이버 증권 종목 메인 페이지에서 국내 시총 순위(예: 코스피 12위 / 코스닥 245위) 조회"""
    code = str(code or "").strip()
    if not code:
        return "-"

    url = mkurl(HOST_FIN_NAVER, "/item/main" + f".naver?code={code}")
    try:
        res = requests.get(url, headers=HEADERS, timeout=10)
        if res.status_code == 200:
            raw_bytes = res.content
            page_text = raw_bytes.decode("utf-8", errors="ignore")
            if "시가총액순위" not in page_text:
                page_text = raw_bytes.decode("cp949", errors="ignore")

            m = re.search(r"시가총액순위\s*</th>\s*<td[^>]*>(.*?)</td>", page_text, flags=re.DOTALL)
            if m:
                clean = re.sub(r"<[^>]+>", "", m.group(1))
                clean = re.sub(r"\s+", " ", clean).strip()
                if clean and re.search(r"\d", clean):
                    return clean
    except Exception as e:
        print(f"국내 시총 순위 조회 오류({code}): {e}")

    return _get_kr_mcap_fallback_map().get(code, "-")


def fetch_us_market_cap_ranks():
    """네이버 미국 증시 시총 상위 API에서 ETF 제외 순수 개별 종목 기준 시총 순위(1~300위) 조회"""
    ranks = {}
    rank_num = 0
    seen = set()

    for page in (1, 2, 3, 4):
        url = mkurl(HOST_API_NAVER, f"/stock/nation/USA/marketValue?page={page}&pageSize=100")
        try:
            res = requests.get(url, headers=HEADERS, timeout=10)
            if res.status_code != 200:
                break
            rows = res.json().get("stocks", [])
            if not rows:
                break
            for item in rows:
                symbol = str(item.get("symbolCode") or item.get("reutersCode", "").split(".")[0]).strip()
                kor_name = str(item.get("stockName", "")).strip()
                eng_name = str(item.get("stockNameEng", "")).strip()
                if not symbol or symbol in seen:
                    continue
                end_type = str(item.get("stockEndType", "")).lower()
                is_etf_etn = (end_type in ("etf", "etn")) or (end_type != "" and end_type != "stock")
                if is_excluded_us_stock(symbol, kor_name, eng_name, is_etf_etn):
                    continue
                seen.add(symbol)
                rank_num += 1
                ranks[symbol] = rank_num
                if rank_num >= 300:
                    return ranks
        except Exception as e:
            print(f"미국 시총 순위 조회 오류(p{page}): {e}")
            break
    return ranks


def _extract_naver_indicator(data, prefix="", suffix=""):
    """네이버 지수·환율·채권·금 API 공통 파싱"""
    info = data.get("exchangeInfo") if isinstance(data, dict) and "exchangeInfo" in data else data
    if not isinstance(info, dict):
        return None

    raw_price = info.get("closePrice") or info.get("calcPrice") or info.get("price")
    if raw_price is None or str(raw_price).strip() == "":
        return None
    price_str = f"{prefix}{str(raw_price).strip()}{suffix}"

    ratio = parse_float(info.get("fluctuationsRatio"), 0.0)
    comp = info.get("compareToPreviousPrice") or info.get("fluctuationsType") or {}
    code = str(comp.get("code", ""))
    name = str(comp.get("name", "")).upper()
    if code in ("4", "5") or name == "FALLING":
        ratio = -abs(ratio)
    elif code in ("1", "2") or name == "RISING":
        ratio = abs(ratio)

    if ratio > 0:
        direction, rate_str = "up", f"+{ratio:.2f}%"
    elif ratio < 0:
        direction, rate_str = "down", f"{ratio:.2f}%"
    else:
        direction, rate_str = "flat", "0.00%"

    return {"value": price_str, "rate": rate_str, "direction": direction}


def _fetch_yahoo_indicator(symbol, prefix="", suffix="", decimals=2):
    """야후 파이낸스 차트 API로 지표(WTI, 미10년물, VIX 등) 조회"""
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
    price = meta.get("regularMarketPrice")
    if price is None and closes:
        price = closes[-1]
    if price is None:
        return None

    prev = meta.get("previousClose")
    if prev is None and len(closes) >= 2:
        prev = closes[-2]

    ratio = ((price - prev) / prev * 100.0) if prev and prev != 0 else 0.0
    if ratio > 0:
        direction, rate_str = "up", f"+{ratio:.2f}%"
    elif ratio < 0:
        direction, rate_str = "down", f"{ratio:.2f}%"
    else:
        direction, rate_str = "flat", "0.00%"

    price_str = f"{prefix}{price:,.{decimals}f}{suffix}"
    return {"value": price_str, "rate": rate_str, "direction": direction}


def fetch_market_indicators():
    """메인 페이지 상단용 10개 주요 시장 지표 수집 (실행 시점 기준)"""
    indicators = []

    naver_specs = [
        ("코스피", mkurl(HOST_M_NAVER, "/api/index/KOSPI/basic"), "", ""),
        ("코스닥", mkurl(HOST_M_NAVER, "/api/index/KOSDAQ/basic"), "", ""),
        ("S&P 500", mkurl(HOST_API_NAVER, "/index/.INX/basic"), "", ""),
        ("나스닥", mkurl(HOST_API_NAVER, "/index/.IXIC/basic"), "", ""),
        ("원/달러", mkurl(HOST_API_NAVER, "/marketindex/exchange/FX_USDKRW"), "", "원"),
        ("미 국채 10년", mkurl(HOST_API_NAVER, "/marketindex/bond/US10YT=RR"), "", "%"),
        ("국내 금", mkurl(HOST_API_NAVER, "/marketindex/metals/M04020000"), "", "원/g"),
    ]

    for label, url, prefix, suffix in naver_specs:
        item = None
        try:
            res = requests.get(url, headers=HEADERS, timeout=10)
            if res.status_code == 200:
                item = _extract_naver_indicator(res.json(), prefix=prefix, suffix=suffix)
        except Exception as e:
            print(f"지표 조회 오류({label}): {e}")

        if item is None and label == "미 국채 10년":
            try:
                item = _fetch_yahoo_indicator("^TNX", suffix="%")
            except Exception as e:
                print(f"지표 예비 조회 오류({label}): {e}")

        indicators.append(
            {"label": label, **(item or {"value": "-", "rate": "-", "direction": "flat"})}
        )

    wti_item = None
    try:
        wti_item = _fetch_yahoo_indicator("CL=F", prefix="$")
    except Exception as e:
        print(f"지표 조회 오류(WTI 유가): {e}")
    indicators.append(
        {"label": "WTI 유가", **(wti_item or {"value": "-", "rate": "-", "direction": "flat"})}
    )

    vix_item = None
    try:
        res = requests.get(mkurl(HOST_API_NAVER, "/index/.VIX/basic"), headers=HEADERS, timeout=10)
        if res.status_code == 200:
            vix_item = _extract_naver_indicator(res.json())
    except Exception as e:
        print(f"지표 조회 오류(VIX): {e}")
    if vix_item is None:
        try:
            vix_item = _fetch_yahoo_indicator("^VIX")
        except Exception as e:
            print(f"지표 예비 조회 오류(VIX): {e}")
    indicators.append(
        {"label": "VIX", **(vix_item or {"value": "-", "rate": "-", "direction": "flat"})}
    )

    btc_item = None
    try:
        res = requests.get(mkurl(HOST_UPBIT, "/v1/ticker?markets=KRW-BTC"), headers=HEADERS, timeout=10)
        if res.status_code == 200 and res.json():
            d = res.json()[0]
            price = float(d.get("trade_price", 0))
            ratio = float(d.get("signed_change_rate", 0)) * 100.0
            if ratio > 0:
                direction, rate_str = "up", f"+{ratio:.2f}%"
            elif ratio < 0:
                direction, rate_str = "down", f"{ratio:.2f}%"
            else:
                direction, rate_str = "flat", "0.00%"
            btc_item = {"value": f"{round(price):,}원", "rate": rate_str, "direction": direction}
    except Exception as e:
        print(f"지표 조회 오류(비트코인): {e}")
    indicators.append(
        {"label": "비트코인", **(btc_item or {"value": "-", "rate": "-", "direction": "flat"})}
    )

    return indicators


def get_latest_traded_date():
    """휴장일 판별을 위해 네이버 증권 KRX 기준 최근 거래일(YYYYMMDD) 조회"""
    url = mkurl(HOST_M_NAVER, "/api/stocks/priceTop/KOSPI?page=1&pageSize=1")
    try:
        res = requests.get(url, headers=HEADERS, timeout=10)
        if res.status_code == 200:
            stocks = res.json().get("stocks", [])
            if stocks:
                traded_at = stocks[0].get("localTradedAt", "")
                return traded_at[:10].replace("-", "") if traded_at else ""
    except Exception:
        pass
    return ""


def get_krx_mobile_fallback_top100():
    """KRX 전용 랭킹 API 실패 시 예비용: ETF/ETN 사전 제외 후 순수 개별 종목 상위 100위 조회"""
    all_stocks = []
    seen = set()
    traded_date = ""

    for market in ["KOSPI", "KOSDAQ"]:
        for page in (1, 2):
            url = mkurl(HOST_M_NAVER, f"/api/stocks/priceTop/{market}?page={page}&pageSize=100")
            res = requests.get(url, headers=HEADERS, timeout=10)
            if res.status_code != 200:
                print(f"네이버 증권 KRX 모바일({market} p{page}) 조회 실패: {res.status_code}")
                continue
            stocks = res.json().get("stocks", [])
            if stocks and not traded_date:
                traded_at = stocks[0].get("localTradedAt", "")
                traded_date = traded_at[:10].replace("-", "") if traded_at else ""

            for item in stocks:
                name = str(item.get("stockName", "")).strip()
                code = str(item.get("itemCode", "")).strip() or name
                if code in seen:
                    continue

                end_type = str(item.get("stockEndType", "")).lower()
                is_etf_etn = end_type in ("etf", "etn")
                if is_excluded_stock(name, is_etf_etn):
                    continue

                raw_val = parse_int(item.get("accumulatedTradingValueRaw"))
                if raw_val == 0:
                    raw_val = parse_int(item.get("accumulatedTradingValue")) * 1_000_000

                seen.add(code)
                all_stocks.append(
                    {
                        "name": name,
                        "symbol": code,
                        "eng_name": "",
                        "rate": parse_float(item.get("fluctuationsRatio"), 0.0),
                        "val": raw_val,
                    }
                )

    all_stocks.sort(key=lambda x: x["val"], reverse=True)
    return all_stocks[:100], traded_date, True


def get_market_top100(mode, now_hour):
    """네이버 주식 전용 랭킹 API(KRX / NXT)에서 ETF/ETN 사전 제외 후 순수 개별 종목 상위 100위 조회"""
    stocks = []
    seen = set()
    first_row = None

    for start_idx in (0, 100):
        url = (
            mkurl(
                HOST_STK_NAVER,
                f"/api/domestic/market/stock/default?tradeType={mode}&marketType=ALL&orderType=priceTop&startIdx={start_idx}&pageSize=100",
            )
        )
        try:
            res = requests.get(url, headers=HEADERS, timeout=10)
        except Exception as e:
            print(f"네이버 증권 {mode} 조회 예외(startIdx={start_idx}): {e}")
            break

        if res.status_code != 200:
            print(f"네이버 증권 {mode} 조회 실패(startIdx={start_idx}): {res.status_code}")
            break

        rows = res.json()
        if not isinstance(rows, list) or not rows:
            break

        if first_row is None:
            first_row = rows[0]

        for row in rows:
            name = str(row.get("itemname", "")).strip()
            code = str(row.get("itemcode", "")).strip() or name
            if code in seen:
                continue

            stock_type = str(row.get("type", "")).upper()
            is_etf_etn = (stock_type in ("EF", "EN", "ETF", "ETN")) or bool(row.get("etfType"))
            if is_excluded_stock(name, is_etf_etn):
                continue

            seen.add(code)
            stocks.append(
                {
                    "name": name,
                    "symbol": code,
                    "eng_name": "",
                    "rate": parse_float(row.get("prevChangeRate"), 0.0),
                    "val": parse_int(row.get("tradeAmount")),
                }
            )
            if len(stocks) >= 100:
                break

        if len(stocks) >= 100:
            break

    if not stocks and mode == "KRX":
        print("KRX 전용 API 응답 없음 → 모바일 API(ETF 사전 제외)로 전환합니다.")
        return get_krx_mobile_fallback_top100()

    if not stocks or first_row is None:
        return [], "", False

    is_open = str(first_row.get("marketStatus", "")).upper() == "OPEN"
    if mode == "NXT" and now_hour < 9:
        updated_at = str(first_row.get("tradableStatusUpdatedAt", ""))
        traded_date = updated_at[:10].replace("-", "") if updated_at else ""
    else:
        traded_date = get_latest_traded_date()

    stocks.sort(key=lambda x: x["val"], reverse=True)
    return stocks[:100], traded_date, is_open


def get_us_top100():
    """네이버 해외주식 미국(USA) 거래대금 상위 API에서 ETF 제외 후 순수 개별 종목 100위 조회"""
    stocks = []
    seen = set()
    traded_date = ""
    market_status = ""

    for page in (1, 2, 3):
        url = mkurl(HOST_API_NAVER, f"/stock/nation/USA/priceTop?page={page}&pageSize=100")
        try:
            res = requests.get(url, headers=HEADERS, timeout=10)
        except Exception as e:
            print(f"네이버 미국 증시 조회 예외(p{page}): {e}")
            break

        if res.status_code != 200:
            print(f"네이버 미국 증시 조회 실패(p{page}): {res.status_code}")
            break

        data = res.json()
        if not market_status:
            market_status = str(data.get("marketStatus", "")).upper()

        rows = data.get("stocks", [])
        if not rows:
            if page == 1 and market_status == "PREOPEN":
                print(f"미국 증시 프리마켓 개장 전({data.get('localOpenTimeDesc', 'PREOPEN')})이라 순위 데이터가 비어 있습니다.")
            break

        if not traded_date:
            traded_at = str(rows[0].get("localTradedAt", ""))
            traded_date = traded_at[:10].replace("-", "") if traded_at else ""

        for item in rows:
            symbol = str(item.get("symbolCode") or item.get("reutersCode", "").split(".")[0]).strip()
            kor_name = str(item.get("stockName", "")).strip()
            eng_name = str(item.get("stockNameEng", "")).strip()
            if not symbol and not kor_name:
                continue

            key = symbol or kor_name
            if key in seen:
                continue

            end_type = str(item.get("stockEndType", "")).lower()
            is_etf_etn = (end_type in ("etf", "etn")) or (end_type != "" and end_type != "stock")
            if is_excluded_us_stock(symbol, kor_name, eng_name, is_etf_etn):
                continue

            display_name = f"{kor_name} ({symbol})" if kor_name and symbol and symbol not in kor_name else (kor_name or symbol)
            seen.add(key)
            stocks.append(
                {
                    "name": display_name,
                    "symbol": symbol,
                    "eng_name": eng_name,
                    "rate": parse_float(item.get("fluctuationsRatio"), 0.0),
                    "val": parse_us_trading_value(item),
                }
            )
            if len(stocks) >= 100:
                break

        if len(stocks) >= 100:
            break

    stocks.sort(key=lambda x: x["val"], reverse=True)
    return stocks[:100], traded_date, market_status


def get_google_news(stock_name):
    queries = [f"{stock_name} 특징주 OR 급등", f"{stock_name} 주가"]
    entries = []

    for q in queries:
        encoded_query = urllib.parse.quote(q)
        rss_url = (
            mkurl(HOST_GNEWS, f"/rss/search?q={encoded_query}+when:1d&hl=ko&gl=KR&ceid=KR:ko")
        )
        feed = feedparser.parse(rss_url)
        if feed.entries:
            entries = feed.entries[:3]
            break

    if not entries:
        return "- 관련 최신 기사 없음"

    return "\n".join(
        f"- {getattr(entry, 'title', '')} ({getattr(entry, 'link', '')})"
        for entry in entries
    )


def get_us_google_news(symbol, eng_name, display_name):
    """미국 주식용 영문 구글 뉴스 RSS 조회"""
    queries = []
    if symbol:
        queries.append(f"{symbol} stock surge OR jump OR rally OR earnings")
        queries.append(f"{symbol} stock news")
    if eng_name:
        queries.append(f'"{eng_name}" stock')

    entries = []
    for q in queries:
        encoded_query = urllib.parse.quote(q)
        rss_url = (
            mkurl(HOST_GNEWS, f"/rss/search?q={encoded_query}+when:2d&hl=en-US&gl=US&ceid=US:en")
        )
        feed = feedparser.parse(rss_url)
        if feed.entries:
            entries = feed.entries[:3]
            break

    if not entries:
        return get_google_news(display_name.split("(")[0].strip())

    return "\n".join(
        f"- {getattr(entry, 'title', '')} ({getattr(entry, 'link', '')})"
        for entry in entries
    )


def send_telegram(text):
    url = mkurl(HOST_TG_API, f"/bot{TELEGRAM_TOKEN}/sendMessage")
    for i in range(0, len(text), 4000):
        payload = {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": text[i : i + 4000],
            "disable_web_page_preview": True,
        }
        res = requests.post(url, json=payload, timeout=10)
        if res.status_code != 200:
            print("텔레그램 전송 오류:", res.text)


def send_telegram_file(file_path, caption=""):
    url = mkurl(HOST_TG_API, f"/bot{TELEGRAM_TOKEN}/sendDocument")
    with open(file_path, "rb") as f:
        res = requests.post(
            url,
            data={"chat_id": TELEGRAM_CHAT_ID, "caption": caption},
            files={"document": f},
            timeout=15,
        )
    if res.status_code != 200:
        print("텔레그램 파일 전송 오류:", res.text)


def get_github_headers():
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def upload_file_to_github(repo_path, content_str, commit_message):
    """GitHub REST API로 파일 업로드(기존 파일이 있으면 덮어쓰기)"""
    if not GITHUB_TOKEN or "여기에_" in GITHUB_TOKEN or not GITHUB_USER or "여기에_" in GITHUB_USER:
        print("GitHub 정보가 입력되지 않아 웹 업로드를 건너뜁니다.")
        return False

    api_url = mkurl(HOST_GH_API, f"/repos/{GITHUB_USER}/{GITHUB_REPO}/contents/{repo_path}")
    gh_headers = get_github_headers()

    sha = None
    get_res = requests.get(api_url, headers=gh_headers, timeout=15)
    if get_res.status_code == 200:
        sha = get_res.json().get("sha")

    encoded = base64.b64encode(content_str.encode("utf-8")).decode("utf-8")
    payload = {"message": commit_message, "content": encoded}
    if sha:
        payload["sha"] = sha

    put_res = requests.put(api_url, headers=gh_headers, json=payload, timeout=20)
    if put_res.status_code in (200, 201):
        return True

    print(f"GitHub 업로드 오류 ({repo_path}): {put_res.status_code} {put_res.text}")
    return False


def fetch_github_report_filenames():
    """GitHub reports 폴더에 저장된 기존 HTML 파일명 목록 조회"""
    api_url = mkurl(HOST_GH_API, f"/repos/{GITHUB_USER}/{GITHUB_REPO}/contents/reports")
    try:
        res = requests.get(api_url, headers=get_github_headers(), timeout=15)
        if res.status_code == 200 and isinstance(res.json(), list):
            return [
                item.get("name", "")
                for item in res.json()
                if str(item.get("name", "")).endswith(".html")
            ]
    except Exception as e:
        print(f"GitHub 목록 조회 오류(무시하고 진행): {e}")
    return []


def render_indicators_section(indicators, updated_str):
    if not indicators:
        return ""
    cards = []
    for ind in indicators:
        label = html.escape(str(ind.get("label", "")))
        value = html.escape(str(ind.get("value", "-")))
        rate = html.escape(str(ind.get("rate", "-")))
        direction = ind.get("direction", "flat")
        rate_cls = "ind-up" if direction == "up" else ("ind-down" if direction == "down" else "ind-flat")
        cards.append(
            f"""
            <div class="ind-card">
              <div class="ind-label">{label}</div>
              <div class="ind-value">{value}</div>
              <div class="ind-rate {rate_cls}">{rate}</div>
            </div>
            """
        )
    return f"""
    <section class="ind-section">
      <div class="ind-header">
        <span class="ind-title">🌐 주요 시장 지표</span>
        <span class="ind-time">업데이트: {updated_str}</span>
      </div>
      <div class="ind-grid">
        {''.join(cards)}
      </div>
    </section>
    """


def render_market_section(items, is_us=False):
    if is_us:
        brief_html = """
        <a class="latest-banner latest-brief" href="us_close.html">
          <div>
            <div class="latest-tag">화~토 07:00 자동 업데이트 · 팩트 기반 시황</div>
            <div class="latest-title">🇺🇸 미국 증시 장마감 시황 브리핑 보기</div>
          </div>
          <span class="latest-arrow">→</span>
        </a>
        """
    else:
        brief_html = """
        <a class="latest-banner latest-brief" href="kr_close.html">
          <div>
            <div class="latest-tag">평일 16:30 자동 업데이트 · 팩트 기반 시황</div>
            <div class="latest-title">📰 한국 증시 장마감 시황 브리핑 보기</div>
          </div>
          <span class="latest-arrow">→</span>
        </a>
        """

    if not items:
        msg = "아직 등록된 미국 증시 리포트가 없습니다." if is_us else "아직 등록된 국내 증시 리포트가 없습니다."
        return brief_html + f'<p class="empty">{msg}</p>'

    filter_html = ""
    if not is_us:
        filter_html = """
        <div class="filters">
          <button class="filter-btn active" data-filter="ALL">전체</button>
          <button class="filter-btn" data-filter="KRX">KRX 정규장</button>
          <button class="filter-btn" data-filter="NXT">NXT 프리·애프터</button>
        </div>
        """

    grouped = defaultdict(list)
    for item in items:
        grouped[item["date"]].append(item)

    today_str = datetime.now().strftime("%Y%m%d")
    groups_html = []
    for date_key in sorted(grouped.keys(), reverse=True):
        fmt_date = f"{date_key[:4]}-{date_key[4:6]}-{date_key[6:]}"
        open_attr = " open" if date_key >= today_str else ""
        cards = []
        for item in grouped[date_key]:
            t = item["time"]
            m = item["mode"]
            fmt_time = f"{t[:2]}:{t[2:]}"
            if m == "US":
                badge_cls = "badge-us"
                session_label = "미국 정규장 마감"
            elif m == "KRX":
                badge_cls = "badge-krx"
                session_label = "정규장"
            else:
                badge_cls = "badge-nxt"
                session_label = "프리마켓" if int(t[:2]) < 9 else "애프터마켓"
            href = f"reports/{html.escape(item['filename'])}"
            cards.append(
                f"""
                <a class="report-card" data-mode="{m}" href="{href}">
                  <div class="card-left">
                    <span class="badge {badge_cls}">{m}</span>
                    <span class="card-time">{fmt_time}</span>
                    <span class="card-session">{session_label}</span>
                  </div>
                  <span class="card-arrow">열기 →</span>
                </a>
                """
            )
        groups_html.append(
            f"""
            <details class="date-group" data-date="{date_key}"{open_attr}>
              <summary class="date-title">
                <span>📅 {fmt_date} <span class="date-count">({len(cards)}건)</span></span>
                <span class="date-toggle"></span>
              </summary>
              <div class="card-grid">
                {''.join(cards)}
              </div>
            </details>
            """
        )

    return brief_html + filter_html + "".join(groups_html)

    latest = items[0]
    d, t, m = latest["date"], latest["time"], latest["mode"]
    latest_label = f"{d[:4]}-{d[4:6]}-{d[6:]} {t[:2]}:{t[2:]} ({m})"
    latest_href = f"reports/{html.escape(latest['filename'])}"
    banner_cls = "latest-banner latest-us" if is_us else "latest-banner"
    icon = "🇺🇸" if is_us else "📈"

    latest_html = f"""
    <a class="{banner_cls}" href="{latest_href}">
      <div>
        <div class="latest-tag">가장 최근 리포트</div>
        <div class="latest-title">{icon} {latest_label} 급등주 바로 보기</div>
      </div>
      <span class="latest-arrow">→</span>
    </a>
    """

    filter_html = ""
    if not is_us:
        filter_html = """
        <div class="filters">
          <button class="filter-btn active" data-filter="ALL">전체</button>
          <button class="filter-btn" data-filter="KRX">KRX 정규장</button>
          <button class="filter-btn" data-filter="NXT">NXT 프리·애프터</button>
        </div>
        """

    grouped = defaultdict(list)
    for item in items:
        grouped[item["date"]].append(item)

    today_str = datetime.now().strftime("%Y%m%d")
    groups_html = []
    for date_key in sorted(grouped.keys(), reverse=True):
        fmt_date = f"{date_key[:4]}-{date_key[4:6]}-{date_key[6:]}"
        open_attr = " open" if date_key >= today_str else ""
        cards = []
        for item in grouped[date_key]:
            t = item["time"]
            m = item["mode"]
            fmt_time = f"{t[:2]}:{t[2:]}"
            if m == "US":
                badge_cls = "badge-us"
                session_label = "미국 정규장 마감"
            elif m == "KRX":
                badge_cls = "badge-krx"
                session_label = "정규장"
            else:
                badge_cls = "badge-nxt"
                session_label = "프리마켓" if int(t[:2]) < 9 else "애프터마켓"
            href = f"reports/{html.escape(item['filename'])}"
            cards.append(
                f"""
                <a class="report-card" data-mode="{m}" href="{href}">
                  <div class="card-left">
                    <span class="badge {badge_cls}">{m}</span>
                    <span class="card-time">{fmt_time}</span>
                    <span class="card-session">{session_label}</span>
                  </div>
                  <span class="card-arrow">열기 →</span>
                </a>
                """
            )
        groups_html.append(
            f"""
            <details class="date-group" data-date="{date_key}"{open_attr}>
              <summary class="date-title">
                <span>📅 {fmt_date} <span class="date-count">({len(cards)}건)</span></span>
                <span class="date-toggle"></span>
              </summary>
              <div class="card-grid">
                {''.join(cards)}
              </div>
            </details>
            """
        )

    return brief_html + latest_html + filter_html + "".join(groups_html)


def build_index_html(report_filenames, indicators=None):
    """10개 주요 시장 지표 + 수동 갱신 버튼 + 국내/미국 분리형 메인 대시보드(index.html) 생성"""
    kr_items = []
    us_items = []

    for fname in set(report_filenames):
        if not fname.endswith(".html"):
            continue
        stem = fname[:-5]
        parts = stem.split("_")
        if len(parts) >= 3 and len(parts[0]) == 8 and len(parts[1]) == 4:
            date_str, time_str, mode = parts[0], parts[1], parts[2].upper()
            entry = {"filename": fname, "date": date_str, "time": time_str, "mode": mode}
            if mode == "US":
                us_items.append(entry)
            else:
                kr_items.append(entry)

    kr_items.sort(key=lambda x: (x["date"], x["time"]), reverse=True)
    us_items.sort(key=lambda x: (x["date"], x["time"]), reverse=True)

    updated_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    indicators_html = render_indicators_section(indicators or [], updated_str)
    kr_section = render_market_section(kr_items, is_us=False)
    us_section = render_market_section(us_items, is_us=True)

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>증시 급등주 리포트 (국내 / 미국)</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ font-family: 'Malgun Gothic', -apple-system, sans-serif; background: #f1f5f9; color: #0f172a; margin: 0; padding: 16px; }}
  .container {{ max-width: 900px; margin: 0 auto; }}
  header {{ background: #1e293b; color: #fff; padding: 20px 22px; border-radius: 14px; margin-bottom: 14px; }}
  .header-top {{ display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 12px; }}
  header h1 {{ margin: 0 0 6px; font-size: 22px; }}
  header p {{ margin: 0; font-size: 13px; color: #cbd5e1; }}
  .refresh-bar {{ display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }}
  .mode-select {{ background: #0f172a; color: #f8fafc; border: 1px solid #475569; border-radius: 8px; padding: 8px 10px; font-size: 13px; font-weight: 600; }}
  .refresh-btn {{ background: #2563eb; color: #fff; border: none; padding: 8px 14px; border-radius: 8px; font-size: 13px; font-weight: 700; cursor: pointer; }}
  .refresh-btn:hover {{ background: #1d4ed8; }}
  .refresh-btn:disabled {{ background: #475569; cursor: not-allowed; }}
  .token-btn {{ background: #334155; color: #fff; border: 1px solid #475569; padding: 8px 10px; border-radius: 8px; font-size: 13px; cursor: pointer; }}
  .token-btn:hover {{ background: #475569; }}
  .refresh-status {{ margin-top: 10px; font-size: 12.5px; color: #38bdf8; min-height: 16px; }}
  .ind-section {{ background: #fff; border-radius: 14px; padding: 16px 18px; margin-bottom: 16px; box-shadow: 0 1px 6px rgba(0,0,0,0.05); }}
  .ind-header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; gap: 8px; flex-wrap: wrap; }}
  .ind-title {{ font-size: 15px; font-weight: 700; color: #1e293b; }}
  .ind-time {{ font-size: 12px; color: #64748b; }}
  .ind-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); gap: 9px; }}
  .ind-card {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 10px; padding: 10px 12px; }}
  .ind-label {{ font-size: 12px; color: #64748b; font-weight: 600; margin-bottom: 4px; }}
  .ind-value {{ font-size: 15px; font-weight: 700; color: #0f172a; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .ind-rate {{ font-size: 12px; font-weight: 700; margin-top: 3px; }}
  .ind-up {{ color: #dc2626; }}
  .ind-down {{ color: #2563eb; }}
  .ind-flat {{ color: #64748b; }}
  .market-tabs {{ display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-bottom: 18px; }}
  .market-tab {{ border: 2px solid #cbd5e1; background: #fff; color: #334155; padding: 13px 16px; border-radius: 12px; font-size: 15px; font-weight: 700; cursor: pointer; transition: all 0.15s; }}
  .market-tab:hover {{ border-color: #64748b; }}
  .market-tab.active {{ background: #0f172a; color: #fff; border-color: #0f172a; box-shadow: 0 3px 10px rgba(15,23,42,0.18); }}
  .latest-banner {{ display: flex; justify-content: space-between; align-items: center; background: linear-gradient(135deg, #2563eb, #1d4ed8); color: #fff; text-decoration: none; padding: 18px 20px; border-radius: 14px; margin-bottom: 14px; box-shadow: 0 4px 12px rgba(37,99,235,0.22); }}
  .latest-banner.latest-us {{ background: linear-gradient(135deg, #059669, #047857); box-shadow: 0 4px 12px rgba(5,150,105,0.22); }}
  .latest-banner.latest-brief {{ background: linear-gradient(135deg, #0f172a, #1e293b); box-shadow: 0 4px 12px rgba(15,23,42,0.22); border: 1px solid #334155; }}
  .latest-banner:hover {{ filter: brightness(1.05); }}
  .latest-tag {{ font-size: 12px; opacity: 0.85; margin-bottom: 4px; }}
  .latest-title {{ font-size: 17px; font-weight: 700; }}
  .latest-arrow {{ font-size: 22px; font-weight: 700; }}
  .filters {{ display: flex; gap: 8px; margin-bottom: 18px; }}
  .filter-btn {{ border: 1px solid #cbd5e1; background: #fff; color: #334155; padding: 8px 16px; border-radius: 999px; font-size: 14px; font-weight: 600; cursor: pointer; }}
  .filter-btn.active {{ background: #0f172a; color: #fff; border-color: #0f172a; }}
  .date-group {{ background: #fff; border-radius: 14px; padding: 16px 20px; margin-bottom: 14px; box-shadow: 0 1px 6px rgba(0,0,0,0.05); }}
  .date-title {{ font-size: 16px; font-weight: 700; margin: 0; color: #1e293b; cursor: pointer; list-style: none; display: flex; justify-content: space-between; align-items: center; user-select: none; }}
  .date-title::-webkit-details-marker {{ display: none; }}
  .date-count {{ font-size: 13px; font-weight: 500; color: #64748b; margin-left: 6px; }}
  .date-toggle {{ font-size: 12px; color: #64748b; font-weight: 600; }}
  .date-group[open] .date-title {{ border-bottom: 1px solid #e2e8f0; padding-bottom: 10px; margin-bottom: 12px; }}
  .date-group[open] .date-toggle::after {{ content: "접기 ▲"; }}
  .date-group:not([open]) .date-toggle::after {{ content: "펼치기 ▼"; }}
  .card-grid {{ display: flex; flex-direction: column; gap: 8px; }}
  .report-card {{ display: flex; justify-content: space-between; align-items: center; padding: 12px 14px; border: 1px solid #e2e8f0; border-radius: 10px; text-decoration: none; color: #0f172a; transition: background 0.15s; }}
  .report-card:hover {{ background: #f8fafc; border-color: #94a3b8; }}
  .card-left {{ display: flex; align-items: center; gap: 10px; }}
  .badge {{ font-size: 12px; font-weight: 700; padding: 3px 9px; border-radius: 6px; }}
  .badge-krx {{ background: #fee2e2; color: #b91c1c; }}
  .badge-nxt {{ background: #dbeafe; color: #1d4ed8; }}
  .badge-us {{ background: #dcfce7; color: #15803d; }}
  .card-time {{ font-size: 15px; font-weight: 700; }}
  .card-session {{ font-size: 13px; color: #64748b; }}
  .card-arrow {{ font-size: 13px; color: #2563eb; font-weight: 600; }}
  .empty {{ text-align: center; color: #64748b; padding: 48px 0; background: #fff; border-radius: 14px; }}
</style>
</head>
<body>
  <div class="container">
    <header>
      <div class="header-top">
        <div>
          <h1>📊 한·미 증시 급등주 리포트</h1>
          <p>순수 개별 종목 거래대금 상위 100위 중 10%↑ 상승 종목 · 최근 업데이트: {updated_str}</p>
        </div>
        <div class="refresh-bar" id="refreshControls" data-repo="{GITHUB_USER}/{GITHUB_REPO}" data-updated="{updated_str}">
          <select id="modeSelect" class="mode-select">
            <option value="auto" selected>자동(현재 시각)</option>
            <option value="krx">KRX 정규장</option>
            <option value="nxt">NXT 프리·애프터</option>
            <option value="us">US 미국 증시</option>
          </select>
          <button id="refreshBtn" class="refresh-btn" type="button">🔄 리포트 갱신</button>
          <button id="tokenBtn" class="token-btn" type="button" title="GitHub 토큰 설정/변경">🔑</button>
        </div>
      </div>
      <div id="refreshStatus" class="refresh-status"></div>
    </header>
    {indicators_html}
    <div class="market-tabs">
      <button class="market-tab active" data-tab="kr">🇰🇷 국내 증시 ({len(kr_items)})</button>
      <button class="market-tab" data-tab="us">🇺🇸 미국 증시 ({len(us_items)})</button>
    </div>
    <div id="panel-kr" class="market-panel">
      {kr_section}
    </div>
    <div id="panel-us" class="market-panel" style="display:none;">
      {us_section}
    </div>
  </div>
  {INDEX_SCRIPT}
</body>
</html>
"""


def update_index_only(today, time_str):
    """급등주가 없는 경우에도 메인 페이지의 10개 시장 지표만 최신 상태로 갱신"""
    indicators = fetch_market_indicators()
    all_reports = fetch_github_report_filenames()
    index_html = build_index_html(all_reports, indicators)
    if upload_file_to_github("index.html", index_html, f"Update market indicators ({today} {time_str})"):
        print(f"메인 페이지 시장 지표 갱신 완료: {get_home_url()}")


def publish_to_github_pages(today, time_str, mode, html_doc):
    """개별 리포트(reports/...) 업로드 후 시장 지표 + 메인 페이지(index.html) 자동 갱신"""
    report_filename = f"{today}_{time_str}_{mode}.html"
    commit_msg = f"Update {mode} stock report ({today} {time_str})"

    ok_archive = upload_file_to_github(f"reports/{report_filename}", html_doc, commit_msg)
    if not ok_archive:
        return None, None

    print("주요 시장 지표 10개 조회 중...")
    indicators = fetch_market_indicators()
    all_reports = fetch_github_report_filenames()
    if report_filename not in all_reports:
        all_reports.append(report_filename)

    index_html = build_index_html(all_reports, indicators)
    upload_file_to_github("index.html", index_html, f"Update index page ({today} {time_str})")

    home_url = get_home_url()
    report_url = f"{home_url}reports/{report_filename}"
    tab_home_url = f"{home_url}#us" if mode == "US" else home_url
    print(f"GitHub 웹 업로드 완료: {report_url}")
    print(f"메인 페이지 주소: {tab_home_url}")
    return report_url, tab_home_url


def render_theme_summary(items):
    """개별 리포트 상단용 테마별 비중(종목 수 기준) 막대 차트 섹션 생성 (클릭 필터링 지원)"""
    if not items:
        return ""

    counts = defaultdict(int)
    for item in items:
        t = str(item.get("theme", "")).strip() or "기타"
        counts[t] += 1

    total = len(items)
    sorted_themes = sorted(counts.items(), key=lambda x: (-x[1], x[0]))

    cards = []
    for idx, (theme_name, cnt) in enumerate(sorted_themes):
        pct = cnt / total * 100.0
        color = THEME_BAR_COLORS[idx % len(THEME_BAR_COLORS)]
        escaped_theme = html.escape(theme_name)
        cards.append(
            f"""
            <div class="theme-item" data-theme="{escaped_theme}" role="button" tabindex="0" title="클릭하여 '{escaped_theme}' 종목만 보기">
              <div class="theme-row">
                <span class="theme-name">{escaped_theme}</span>
                <span class="theme-stat">{cnt}개 ({pct:.1f}%)</span>
              </div>
              <div class="theme-bar-bg">
                <div class="theme-bar-fill" style="width: {pct:.1f}%; background: {color};"></div>
              </div>
            </div>
            """
        )

    return f"""
    <section class="theme-section">
      <div class="theme-header">
        <div class="theme-title">📊 테마별 비중 (종목 수 기준) <span class="theme-hint">· 클릭 시 해당 테마만 표시</span></div>
        <button type="button" id="themeResetBtn" class="theme-reset-btn" style="display:none;">전체 보기</button>
      </div>
      <div class="theme-grid">
        {''.join(cards)}
      </div>
    </section>
    """


def save_html_report(today, time_str, mode, items):
    os.makedirs(SAVE_DIR, exist_ok=True)
    file_path = os.path.join(SAVE_DIR, f"{today}_{time_str}_{mode}_급등주.html")
    formatted_date = f"{today[:4]}-{today[4:6]}-{today[6:]}"
    formatted_time = f"{time_str[:2]}:{time_str[2:]}"
    is_us = mode == "US"
    val_sort_type = "usd" if is_us else "krw"
    icon = "🇺🇸" if is_us else "📈"
    market_title = "미국 증시" if is_us else "한국 증시"

    rows_html = []
    for idx, item in enumerate(items, 1):
        name = html.escape(str(item.get("name", "")))
        rate = html.escape(str(item.get("rate", "")))
        trading_value = html.escape(str(item.get("trading_value", "-")))
        mcap_rank = html.escape(str(item.get("market_cap_rank", "-")))
        raw_theme = str(item.get("theme", "")).strip() or "기타"
        theme = html.escape(raw_theme)
        catalyst = html.escape(str(item.get("catalyst", "")))
        news_title = html.escape(str(item.get("news_title", "관련 최신 기사 없음")))
        news_link = str(item.get("news_link", "")).strip()

        if news_link.startswith("http"):
            safe_link = html.escape(news_link)
            news_cell = f'<a href="{safe_link}" target="_blank" rel="noopener">{news_title}</a>'
        else:
            news_cell = news_title

        rows_html.append(
            f"""
            <tr data-theme="{theme}">
                <td class="num">{idx}</td>
                <td class="name">{name}</td>
                <td class="rate">{rate}</td>
                <td class="value">{trading_value}</td>
                <td class="rank">{mcap_rank}</td>
                <td>{theme}</td>
                <td>{catalyst}</td>
                <td class="news">{news_cell}</td>
            </tr>
            """
        )

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    tbody_html = "".join(rows_html)
    theme_summary_html = render_theme_summary(items)
    home_url = get_home_url()
    home_href = f"{home_url}#us" if (home_url and is_us) else home_url
    home_btn_html = (
        f'<a class="home-link" href="{html.escape(home_href)}">← 전체 리포트 목록 (홈)</a>'
        if home_href
        else ""
    )

    html_doc = f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{formatted_date} {formatted_time} {market_title} 거래대금 상위 100위 급등주 ({mode}, 10%↑)</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ font-family: 'Malgun Gothic', -apple-system, sans-serif; background: #f5f7fa; color: #222; margin: 0; padding: 16px; }}
  .container {{ max-width: 1280px; margin: 0 auto; background: #fff; padding: 20px; border-radius: 12px; box-shadow: 0 2px 12px rgba(0,0,0,0.08); }}
  .top-bar {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: 8px; }}
  .home-link {{ display: inline-block; font-size: 13px; font-weight: 600; color: #1d4ed8; text-decoration: none; background: #eff6ff; padding: 6px 12px; border-radius: 8px; }}
  .home-link:hover {{ background: #dbeafe; }}
  h1 {{ font-size: 20px; margin: 0; color: #111; }}
  .meta {{ color: #666; font-size: 13px; margin-bottom: 16px; }}
  .theme-section {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 12px; padding: 16px 18px; margin-bottom: 18px; }}
  .theme-header {{ display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 12px; flex-wrap: wrap; }}
  .theme-title {{ font-size: 15px; font-weight: 700; color: #1e293b; }}
  .theme-hint {{ font-size: 12px; font-weight: 500; color: #64748b; }}
  .theme-reset-btn {{ background: #1e293b; color: #fff; border: none; border-radius: 999px; padding: 5px 12px; font-size: 12px; font-weight: 600; cursor: pointer; }}
  .theme-reset-btn:hover {{ background: #334155; }}
  .theme-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 10px 16px; }}
  .theme-item {{ display: flex; flex-direction: column; gap: 6px; padding: 8px 10px; border-radius: 8px; border: 1.5px solid transparent; cursor: pointer; transition: background 0.15s, border-color 0.15s, opacity 0.15s; user-select: none; }}
  .theme-item:hover {{ background: #eef2ff; }}
  .theme-item.active {{ background: #eff6ff; border-color: #2563eb; }}
  .theme-item.dimmed {{ opacity: 0.42; }}
  .theme-item.dimmed:hover {{ opacity: 0.8; }}
  .theme-row {{ display: flex; justify-content: space-between; align-items: baseline; gap: 8px; font-size: 13.5px; }}
  .theme-name {{ font-weight: 700; color: #0f172a; }}
  .theme-stat {{ font-size: 12.5px; color: #475569; white-space: nowrap; }}
  .theme-bar-bg {{ width: 100%; height: 8px; background: #e2e8f0; border-radius: 999px; overflow: hidden; }}
  .theme-bar-fill {{ height: 100%; border-radius: 999px; min-width: 6px; }}
  .table-wrap {{ overflow-x: auto; -webkit-overflow-scrolling: touch; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
  th, td {{ padding: 11px 12px; border-bottom: 1px solid #e5e8eb; text-align: left; vertical-align: top; line-height: 1.5; }}
  th {{ background: #1e293b; color: #fff; font-weight: 600; white-space: nowrap; }}
  th.sortable {{ cursor: pointer; user-select: none; position: relative; padding-right: 26px; }}
  th.sortable:hover {{ background: #334155; }}
  th.sortable::after {{ content: "↕"; position: absolute; right: 8px; opacity: 0.45; font-size: 12px; }}
  th.sortable.asc::after {{ content: "▲"; opacity: 1; color: #38bdf8; }}
  th.sortable.desc::after {{ content: "▼"; opacity: 1; color: #38bdf8; }}
  tr:hover {{ background: #f8fafc; }}
  .num {{ text-align: center; color: #64748b; width: 36px; }}
  .name {{ font-weight: 700; white-space: nowrap; }}
  .rate {{ color: #d92b2b; font-weight: 700; white-space: nowrap; }}
  .value {{ color: #0f172a; font-weight: 600; white-space: nowrap; }}
  .rank {{ color: #334155; font-weight: 600; white-space: nowrap; }}
  .news a {{ color: #1d4ed8; text-decoration: none; }}
  .news a:hover {{ text-decoration: underline; }}
</style>
</head>
<body>
  <div class="container">
    <div class="top-bar">
      <h1>{icon} {formatted_date} {formatted_time} {market_title} 거래대금 상위 100위 내 급등주 ({mode}, 10%↑)</h1>
      {home_btn_html}
    </div>
    <div class="meta">기준 시장: {mode} (개별 종목 100위 기준) · 기본 정렬: 거래대금순 · 총 {len(items)}개 종목 · 생성 시각: {now_str} · 열 제목을 누르면 정렬됩니다.</div>
    {theme_summary_html}
    <div class="table-wrap">
      <table id="stockTable">
        <thead>
          <tr>
            <th class="sortable" data-type="number">#</th>
            <th class="sortable" data-type="text">종목명</th>
            <th class="sortable" data-type="number">{mode} 상승률</th>
            <th class="sortable desc" data-type="{val_sort_type}" data-dir="desc">{mode} 거래대금</th>
            <th class="sortable" data-type="rank">시총 순위</th>
            <th class="sortable" data-type="text">테마</th>
            <th>주요 호재</th>
            <th>연관 최신 기사</th>
          </tr>
        </thead>
        <tbody>
          {tbody_html}
        </tbody>
      </table>
    </div>
  </div>
  {SORT_SCRIPT}
</body>
</html>
"""
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(html_doc)

    return file_path, html_doc


def format_telegram_text(today, time_str, mode, items, report_url=None, home_url=None):
    formatted_time = f"{time_str[:2]}:{time_str[2:]}"
    icon = "🇺🇸" if mode == "US" else "📈"
    market_label = "미국 증시" if mode == "US" else "거래대금 상위 100위 내"
    header = [f"{icon} {today} {formatted_time} {market_label} 급등주 ({mode}, 10%↑ · 거래대금순)"]
    if report_url:
        header.append(f"🌐 이번 리포트 보기: {report_url}")
    if home_url:
        header.append(f"🏠 전체 목록(홈): {home_url}")
    lines = ["\n".join(header)]

    for idx, item in enumerate(items, 1):
        name = item.get("name", "")
        rate = item.get("rate", "")
        trading_value = item.get("trading_value", "-")
        mcap_rank = item.get("market_cap_rank", "-")
        theme = item.get("theme", "")
        catalyst = item.get("catalyst", "")
        news_title = item.get("news_title", "관련 최신 기사 없음")
        news_link = item.get("news_link", "")

        rank_part = f" | 시총 {mcap_rank}" if mcap_rank and mcap_rank != "-" else ""
        block = [
            f"{idx}. {name} ({rate} | {mode} 거래대금 {trading_value}{rank_part})",
            f"- 테마: {theme}",
            f"- 호재: {catalyst}",
            f"- 기사: {news_title}",
        ]
        if news_link:
            block.append(f"  {news_link}")
        lines.append("\n".join(block))

    return "\n\n".join(lines)


def safe_parse_gemini_json(raw_text):
    """Gemini JSON 응답에서 비이스케이프 따옴표·코드블록이 섞여도 안전하게 파싱"""
    text = str(raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)

    start, end = text.find("["), text.rfind("]")
    if start != -1 and end != -1 and end > start:
        text = text[start : end + 1]

    try:
        data = json.loads(text)
        if isinstance(data, list):
            return data
    except json.JSONDecodeError:
        pass

    cleaned = re.sub(r",\s*([\]}])", r"\1", text)
    try:
        data = json.loads(cleaned)
        if isinstance(data, list):
            return data
    except json.JSONDecodeError:
        pass

    recovered = []
    keys = ["name", "rate", "trading_value", "theme", "catalyst", "news_title", "news_link"]
    for block in re.findall(r"\{[^{}]*\}", cleaned, flags=re.DOTALL):
        obj = {}
        for idx, k in enumerate(keys):
            next_alts = "|".join(re.escape(nk) for nk in keys[idx + 1 :])
            if next_alts:
                pat = rf'"{k}"\s*:\s*"(.*?)"\s*,\s*"(?:{next_alts})"'
            else:
                pat = rf'"{k}"\s*:\s*"(.*?)"\s*\}}'
            m = re.search(pat, block, flags=re.DOTALL)
            if m:
                obj[k] = m.group(1).replace('\\"', '"').replace("\n", " ").strip()
        if obj.get("name"):
            recovered.append(obj)

    if recovered:
        print(f"JSON 일부 깨짐 자동 복구 완료 ({len(recovered)}개 종목)")
        return recovered

    raise ValueError("Gemini JSON 응답 복구에 실패했습니다.")


def main():
    now = datetime.now()
    today = now.strftime("%Y%m%d")
    time_str = now.strftime("%H%M")
    is_manual = len(sys.argv) > 1 and sys.argv[1].lower() in ("krx", "nxt", "us")

    if is_manual:
        mode = sys.argv[1].upper()
    else:
        if now.hour < 8:
            mode = "US"
        elif 9 <= now.hour < 17:
            mode = "KRX"
        else:
            mode = "NXT"

    print(f"[{today} {time_str}] 네이버 증권({mode}) 순수 개별 종목 거래대금 상위 100위 조회 시작...")

    if mode == "US":
        top100, traded_date, market_status = get_us_top100()
        if not top100:
            print("네이버 미국 증시 데이터를 불러오지 못했습니다.")
            return
        expected_us_date = (now - timedelta(days=1)).strftime("%Y%m%d")
        if not is_manual and traded_date and traded_date != expected_us_date:
            print(f"[{today}] 미국 증시 휴장일입니다. (최근 거래일: {traded_date}, 예상 거래일: {expected_us_date})")
            return
    else:
        top100, traded_date, is_open = get_market_top100(mode, now.hour)
        if not top100:
            print(f"네이버 증권({mode}) 데이터를 불러오지 못했습니다.")
            return
        if mode == "NXT" and now.hour < 9 and not is_manual and not is_open:
            print(f"[{today}] NXT 프리마켓 미개장(휴장일)입니다.")
            return
        if not is_manual and traded_date and traded_date != today:
            print(f"[{today}] 휴장일입니다. (최근 거래일: {traded_date})")
            return

    targets = []
    for item in top100:
        name = item["name"]
        rate = item["rate"]
        if rate >= 10.0:
            rate_str = f"+{rate:.2f}%"
            val = item["val"]
            val_str = format_usd(val) if mode == "US" else format_krw(val)
            targets.append((name, val, rate, rate_str, val_str, item.get("symbol", ""), item.get("eng_name", "")))

    targets.sort(key=lambda x: x[1], reverse=True)
    val_map = {name: val for name, val, _, _, _, _, _ in targets}

    if not targets:
        update_index_only(today, time_str)
        send_telegram(f"[{today} {time_str[:2]}:{time_str[2:]}] {mode} 거래대금 상위 100위 중 조건에 해당하는 급등 종목이 없습니다.")
        print("조건 해당 종목 없음 (지표 갱신 및 안내 메시지 전송 완료)")
        return

    print(f"급등 종목 {len(targets)}개 시총 순위 조회 중...")
    rank_map = {}
    norm_rank_map = {}
    if mode == "US":
        us_ranks = fetch_us_market_cap_ranks()
        for name, _, _, _, _, symbol, _ in targets:
            if not us_ranks:
                rank_str = "-"
            else:
                r = us_ranks.get(symbol)
                rank_str = f"미국 {r}위" if r else "300위 밖"
            rank_map[name] = rank_str
            norm_rank_map[re.sub(r"\s+", "", name)] = rank_str
    else:
        for name, _, _, _, _, symbol, _ in targets:
            rank_str = fetch_kr_market_cap_rank(symbol)
            rank_map[name] = rank_str
            norm_rank_map[re.sub(r"\s+", "", name)] = rank_str

    stock_info_list = []
    for name, _, _, rate_str, val_str, symbol, eng_name in targets:
        if mode == "US":
            news_text = get_us_google_news(symbol, eng_name, name)
        else:
            news_text = get_google_news(name)
        stock_info_list.append(
            f"종목명: {name} | 상승률: {rate_str} | 거래대금: {val_str}\n관련 뉴스:\n{news_text}"
        )

    raw_data = "\n\n".join(stock_info_list)

    client = genai.Client(api_key=GEMINI_API_KEY)
    if mode == "US":
        prompt = f"""
아래는 {today} 미국 증시(US) 순수 개별 종목 거래대금 상위 100위 중 10% 이상 상승한 종목(ETF/ETN 제외)과 구글 뉴스 최신 영문 기사 목록입니다.
각 종목의 정보를 아래 JSON 배열 형식으로만 반환해 주세요.
- name, rate, trading_value는 입력 데이터의 문자열을 토씨 하나 바꾸지 말고 그대로 유지하고, 입력된 순서를 그대로 유지하세요.
- theme는 비슷한 성격의 종목끼리 가급적 동일한 핵심 테마명(예: 빅테크 AI·SW, 반도체·소부장, 바이오·의료기기, 전력·에너지 등)으로 통일해 간결하게 작성하세요.
- theme, catalyst, news_title은 한국어로 자연스럽게 요약·번역해 작성하되, 문자열 내부에 큰따옴표(") 대신 작은따옴표(')를 사용하세요. (news_link는 원문 URL 그대로 유지)

[JSON 형식]
[
  {{
    "name": "종목명 (티커)",
    "rate": "+18.50%",
    "trading_value": "$450.2M",
    "theme": "핵심 테마 (한국어로 간결하게)",
    "catalyst": "주요 상승 호재 요약 (한국어 1~2문장)",
    "news_title": "가장 연관성 높은 최신 기사 헤드라인 한국어 번역 (없으면 '관련 최신 기사 없음')",
    "news_link": "해당 기사의 URL (없으면 빈 문자열 '')"
  }}
]

[데이터]
{raw_data}
"""
    else:
        prompt = f"""
아래는 {today} 한국 증시({mode}) 순수 개별 종목 거래대금 상위 100위 중 10% 이상 상승한 종목(ETF/ETN/인버스/곱버스 제외)과 구글 뉴스 최신 기사 목록입니다.
각 종목의 정보를 아래 JSON 배열 형식으로만 반환해 주세요.
- name, rate, trading_value는 입력 데이터의 문자열을 토씨 하나 바꾸지 말고 그대로 유지하고, 입력된 순서를 그대로 유지하세요.
- theme는 비슷한 성격의 종목끼리 가급적 동일한 핵심 테마명(예: 반도체·소부장, 바이오·의료기기, 전력·전선, 화장품·소비재, 우주항공·방산 등)으로 통일해 간결하게 작성하세요.
- theme, catalyst, news_title 문자열 내부에는 큰따옴표(") 대신 작은따옴표(')를 사용하세요.

[JSON 형식]
[
  {{
    "name": "종목명",
    "rate": "+29.95%",
    "trading_value": "175억원",
    "theme": "핵심 테마 (간결하게)",
    "catalyst": "주요 상승 호재 요약 (1~2문장)",
    "news_title": "가장 연관성 높은 최신 기사 헤드라인 1개 (없으면 '관련 최신 기사 없음')",
    "news_link": "해당 기사의 URL (없으면 빈 문자열 '')"
  }}
]

[데이터]
{raw_data}
"""

    models_to_try = [
        "gemini-3.5-flash-lite",
        "gemini-3.6-flash",
        "gemini-3.8-flash",
    ]
    items = None
    last_error = None

    for model_name in models_to_try:
        for attempt in range(1, 3):
            try:
                print(f"Gemini 요청 중... (모델: {model_name}, 시도 {attempt}/2)")
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(response_mime_type="application/json"),
                )
                items = safe_parse_gemini_json(response.text)
                break
            except Exception as e:
                last_error = e
                err_msg = str(e)
                print(f"[{model_name}] 오류 ({attempt}/2회): {err_msg}")
                if not any(
                    code in err_msg
                    for code in ("503", "429", "404", "UNAVAILABLE", "RESOURCE_EXHAUSTED", "JSON", "복구")
                ):
                    raise
                if attempt < 2:
                    print("5초 후 다시 시도합니다...")
                    time.sleep(5)
        if items is not None:
            break
        print(f"{model_name} 혼잡/파싱 실패 → 다음 예비 모델로 전환합니다...")

    if items is None:
        send_telegram(f"[{today}] 모든 Gemini 모델 요청에 실패했습니다.\n오류: {last_error}")
        raise last_error

    for item in items:
        item_name = str(item.get("name", "")).strip()
        rank_val = rank_map.get(item_name)
        if not rank_val:
            rank_val = norm_rank_map.get(re.sub(r"\s+", "", item_name), "-")
        item["market_cap_rank"] = rank_val

    items.sort(key=lambda x: val_map.get(str(x.get("name", "")).strip(), -1), reverse=True)

    html_path, html_doc = save_html_report(today, time_str, mode, items)
    print(f"HTML 표 파일 저장 완료: {html_path}")

    report_url, home_url = publish_to_github_pages(today, time_str, mode, html_doc)

    send_telegram(format_telegram_text(today, time_str, mode, items, report_url, home_url))
    caption = f"📊 {today} {time_str[:2]}:{time_str[2:]} {mode} 급등주 표 리포트 (거래대금순)"
    if home_url:
        caption += f"\n🏠 메인 홈: {home_url}"
    send_telegram_file(html_path, caption=caption)
    print("텔레그램 전송 완료!")


if __name__ == "__main__":
    main()
