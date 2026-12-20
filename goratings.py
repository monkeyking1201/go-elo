"""
goratings.org 對手查詢：抓排名表（中文＋英文名）、繁簡互通的搜尋、出生年、分數換算。
解析與搜尋不依賴 Streamlit，可單獨測試；抓網頁用 requests（Streamlit 伺服器上執行）。
"""

import re
import difflib
import unicodedata
import statistics
from html.parser import HTMLParser

BASE = "https://www.goratings.org"
UA = {"User-Agent": "Mozilla/5.0 (go-elo team rating tool; contact via GitHub monkeyking1201)"}
CC_NAME = {"cn": "中國", "kr": "韓國", "jp": "日本", "tw": "台灣", "na": "北美", "egf": "歐洲"}

try:
    import opencc
    _T2S = opencc.OpenCC("t2s")
    _S2T = opencc.OpenCC("s2t")
except Exception:          # 套件沒裝也能跑，只是繁簡不互通
    _T2S = _S2T = None


def display_name(p: dict) -> str:
    """存進對手庫用的名字：中國選手的簡體轉成繁體，其他照原樣"""
    return _S2T.convert(p["name_zh"]) if (_S2T and p.get("cc") == "cn") else p["name_zh"]


def t2s(s: str) -> str:
    return _T2S.convert(s) if _T2S else s


def fix_chars(s: str) -> str:
    """韓國網站常用「相容漢字」（例如 李 U+F9E1、金 U+F90A），外觀一樣但編碼不同；
    NFKC 轉回標準字（也把全形英數標點轉半形）"""
    return unicodedata.normalize("NFKC", str(s))


def norm(s: str) -> str:
    """比對用：統一相容漢字、轉簡體、去空白標點、小寫"""
    s = t2s(fix_chars(s)).lower()
    return re.sub(r"[\s\.\-·・'’()（）]", "", s)


# ─── 解析排名表 ──────────────────────────────────────────────────────────────
class _ListParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows, self._row, self._cell, self._in_td = [], None, None, False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "tr":
            self._row = {"cells": [], "href": "", "flag": ""}
        elif tag == "td" and self._row is not None:
            self._in_td, self._cell = True, ""
        elif tag == "a" and self._in_td and self._row is not None and not self._row["href"]:
            self._row["href"] = a.get("href", "")
        elif tag == "img" and self._in_td and self._row is not None:
            alt = (a.get("alt") or "").split()[0] if a.get("alt") else ""
            src = (a.get("src") or "").rsplit("/", 1)[-1].split(".")[0]
            self._row["flag"] = alt or src

    def handle_endtag(self, tag):
        if tag == "td" and self._in_td:
            self._row["cells"].append(self._cell.strip())
            self._in_td = False
        elif tag == "tr" and self._row is not None:
            if len(self._row["cells"]) >= 5 and self._row["href"]:
                self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._in_td:
            self._cell += data


def player_id(href: str) -> str:
    m = re.search(r"players/([^/]+)\.html", href or "")
    return m.group(1) if m else ""


def parse_list(html_text: str) -> list:
    """排名頁 → [{"id","name","sex","cc","rating","rank"}]"""
    p = _ListParser()
    p.feed(html_text)
    out = []
    for r in p.rows:
        c = r["cells"]
        try:
            rating = int(re.sub(r"\D", "", c[4]))
        except ValueError:
            continue
        out.append({"id": player_id(r["href"]), "name": c[1], "sex": c[2],
                    "cc": r["flag"], "rating": rating, "rank": int(re.sub(r"\D", "", c[0]) or 0)})
    return out


def merge_lists(zh: list, en: list) -> list:
    """中文版＋英文版用棋手 ID 合併，每人有 name_zh 與 name_en"""
    en_by = {p["id"]: p["name"] for p in en}
    return [{**p, "name_zh": p["name"], "name_en": en_by.get(p["id"], "")} for p in zh]


def parse_birth_year(html_text: str):
    m = re.search(r"(?:生日|Date of birth|Birth)\s*</th>\s*<td[^>]*>\s*(\d{4})", html_text)
    return int(m.group(1)) if m else None


# ─── 抓網頁 ──────────────────────────────────────────────────────────────────
def _get_text(url: str, timeout: int) -> str:
    """goratings 的回應沒有標 charset，requests 會當成 ISO-8859-1 解碼，中文變亂碼；一律用 UTF-8"""
    import requests
    r = requests.get(url, headers=UA, timeout=timeout)
    r.raise_for_status()
    return r.content.decode("utf-8", errors="replace")


def looks_garbled(players: list) -> bool:
    """快取裡的中文名若是 UTF-8 被當 latin-1 解出來的亂碼（例如「ä¸åé¼」）就不能用"""
    zh = [p.get("name_zh", "") for p in players if p.get("name_zh")]
    return bool(zh) and sum(any("\u00c0" <= ch <= "\u00ff" for ch in n) for n in zh) > len(zh) / 2


def repair(text: str) -> str:
    """把 UTF-8 被當 latin-1 解碼的亂碼還原；本來就正常的字串原樣傳回"""
    try:
        return text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text


def fetch_all(timeout: int = 25) -> list:
    zh = parse_list(_get_text(f"{BASE}/zh/", timeout))
    en = parse_list(_get_text(f"{BASE}/en/", timeout))
    if len(zh) < 100:
        raise RuntimeError(f"goratings 排名表只讀到 {len(zh)} 人，網站格式可能改了")
    out = merge_lists(zh, en)
    if looks_garbled(out):
        raise RuntimeError("goratings 中文名解碼成亂碼")
    return out


VKS_URL = "https://go.vks.tw/goratings"   # 台灣人做的 goratings 鏡像（繁體名），當備援


def parse_vks(data: dict) -> list:
    out = []
    for r in data.get("data", []):
        out.append({"id": "", "name": r["name"], "name_zh": r["name"], "name_en": "",
                    "sex": "♂" if str(r.get("male")) == "1" else "♀", "cc": str(r.get("country", "")).lower(),
                    "rating": int(r["elo"]), "rank": int(r.get("rank") or 0)})
    return out


def fetch_vks(timeout: int = 20) -> list:
    import requests
    players = parse_vks(requests.get(VKS_URL, headers=UA, timeout=timeout).json())
    if len(players) < 100:
        raise RuntimeError("備援網站資料不完整")
    return players


def fetch_birth_year(pid: str, timeout: int = 15):
    if not pid:
        return None
    import requests
    return parse_birth_year(_get_text(f"{BASE}/zh/players/{pid}.html", timeout))


# ─── 搜尋 ────────────────────────────────────────────────────────────────────
def search(players: list, query: str, limit: int = 8) -> list:
    """
    繁體、簡體、英文都能找；先找「包含」，找不到才用相似度。
    結果依分數高到低（同名時強的人通常才是要找的），一律交給教練點選確認，不自動選。
    """
    q = norm(query)
    if not q:
        return []
    hits = [p for p in players if q in norm(p["name_zh"]) or (p.get("name_en") and q in norm(p["name_en"]))]
    if not hits:
        keys = {}
        for p in players:
            keys.setdefault(norm(p["name_zh"]), []).append(p)
            if p.get("name_en"):
                keys.setdefault(norm(p["name_en"]), []).append(p)
        for k in difflib.get_close_matches(q, list(keys), n=limit, cutoff=0.5):
            hits.extend(keys[k])
        seen, uniq = set(), []
        for p in hits:
            if p["id"] not in seen:
                seen.add(p["id"])
                uniq.append(p)
        return uniq[:limit]
    return sorted(hits, key=lambda p: -p["rating"])[:limit]


# ─── 換算：goratings → 教練的分數尺度 ─────────────────────────────────────────
def team_offset(gr_players: list, my_players: list, min_n: int = 5):
    """
    用「兩邊都有的台灣選手」算差距中位數（中位數不受個別離群值影響，Muse 稽核意見）。
    my_players: [{"姓名","等級分","類型"}]，代號不算。
    回傳 (offset, pairs[(姓名, 我方, goratings)])；人數不足時 offset=0
    """
    gr_tw = {norm(p["name_zh"]): p for p in gr_players if p.get("cc") == "tw"}
    pairs = []
    for m in my_players:
        if m.get("類型") == "代號":
            continue
        g = gr_tw.get(norm(m["姓名"]))
        if g:
            pairs.append((m["姓名"], int(m["等級分"]), g["rating"]))
    if len(pairs) < min_n:
        return 0, pairs
    return round(statistics.median(a - b for _, a, b in pairs)), pairs
