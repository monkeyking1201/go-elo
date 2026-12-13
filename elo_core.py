"""
等級分核心計算（不依賴 Streamlit / Google Sheets，可單獨測試）

選手類型：
  隊員 — 自己隊上的選手，正常加減分
  對手 — 有名有姓的隊外選手，正常加減分
  代號 — 「三千二星中國」這類代表某個分數段的記錄標的；分數固定不動（錨點）
"""

import re
from datetime import date, timedelta

K_FACTOR = 16
TYPE_MEMBER, TYPE_OPP, TYPE_ANCHOR = "隊員", "對手", "代號"
PLAYER_TYPES = [TYPE_MEMBER, TYPE_OPP, TYPE_ANCHOR]
TEAM_ELITE, TEAM_NEW = "菁英", "新銳"
GAME_TYPES = ["隊內", "正式", "交流"]

# 舊版寫死在程式裡的隊伍名單（選手表還沒有「隊別」欄時的後備值）
LEGACY_ELITE = [1, 2, 3, 4, 5, 6, 7, 8, 9]
LEGACY_NEW = [10, 11, 12, 13, 14, 15, 16, 17, 43]

PLACEHOLDER_RE = re.compile(r"(星中國|星韓國|星日本|女中國|女韓國|女日本|國內女|隊外選手|柳道|院生|業餘強豪)")
_CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


# ─── Elo ────────────────────────────────────────────────────────────────────
def expected(r_a: float, r_b: float) -> float:
    """A 對 B 的預期勝率"""
    return 1 / (1 + 10 ** ((r_b - r_a) / 400))


def elo_delta(r_w: int, r_l: int, k: int = K_FACTOR) -> int:
    return round(k * (1 - expected(r_w, r_l)))


def settle(players: dict, pairs: list, k: int = K_FACTOR) -> list:
    """
    依序結算多盤對局（只在記憶體裡算，不寫入任何地方）。

    players: {號碼: {"name": str, "rating": int, "type": str}}，會被就地更新
    pairs:   [(勝者號碼, 敗者號碼), ...]
    回傳每盤的結果 dict；代號選手的分數不變。
    """
    results = []
    for w, l in pairs:
        if w not in players:
            raise KeyError(f"找不到號碼 {w}")
        if l not in players:
            raise KeyError(f"找不到號碼 {l}")
        if w == l:
            raise ValueError(f"勝敗同一人（{w}）")
        pw, pl = players[w], players[l]
        old_w, old_l = int(pw["rating"]), int(pl["rating"])
        delta = elo_delta(old_w, old_l, k)
        new_w = old_w if pw.get("type") == TYPE_ANCHOR else old_w + delta
        new_l = old_l if pl.get("type") == TYPE_ANCHOR else old_l - delta
        pw["rating"], pl["rating"] = new_w, new_l
        results.append({
            "w": w, "l": l, "w_name": pw["name"], "l_name": pl["name"],
            "old_w": old_w, "old_l": old_l, "new_w": new_w, "new_l": new_l,
            "delta": delta,
            "w_anchor": pw.get("type") == TYPE_ANCHOR,
            "l_anchor": pl.get("type") == TYPE_ANCHOR,
        })
    return results


# ─── 選手分類建議（初始化用） ────────────────────────────────────────────────
def nominal_rating(name: str):
    """「三千二星中國」→ 3200、「二千九女中國」→ 2900、「三千星中國」→ 3000；解析不到回傳 None"""
    m = re.match(r"([一二三四五六七八九])千([一二三四五六七八九])?", name)
    if not m:
        return None
    return _CN[m.group(1)] * 1000 + (_CN[m.group(2)] * 100 if m.group(2) else 0)


def suggest_type(num: int, name: str) -> str:
    if num in LEGACY_ELITE or num in LEGACY_NEW:
        return TYPE_MEMBER
    if PLACEHOLDER_RE.search(name):
        return TYPE_ANCHOR
    return TYPE_OPP


def suggest_team(num: int) -> str:
    if num in LEGACY_ELITE:
        return TEAM_ELITE
    if num in LEGACY_NEW:
        return TEAM_NEW
    return ""


def suggest_rows(players: list) -> list:
    """
    players: [{"號碼", "姓名", "等級分"}]
    回傳初始化建議：類型、隊別、建議等級分（代號若名稱帶分數，就校正回名義分數）
    """
    out = []
    for p in players:
        num, name, rating = int(p["號碼"]), str(p["姓名"]), int(p["等級分"])
        t = suggest_type(num, name)
        nominal = nominal_rating(name) if t == TYPE_ANCHOR else None
        out.append({
            "號碼": num, "姓名": name, "類型": t, "隊別": suggest_team(num),
            "目前等級分": rating,
            "建議等級分": nominal if nominal is not None else rating,
        })
    return out


# ─── 選單排序 ───────────────────────────────────────────────────────────────
def option_order(players: list) -> list:
    """隊員（依號碼）→ 對手（依號碼）→ 代號（依分數高到低）"""
    rank = {TYPE_MEMBER: 0, TYPE_OPP: 1, TYPE_ANCHOR: 2}

    def key(p):
        t = p.get("類型") or TYPE_OPP
        return (rank.get(t, 1), -int(p["等級分"]) if t == TYPE_ANCHOR else int(p["號碼"]))

    return sorted(players, key=key)


def option_label(p: dict) -> str:
    base = f"{int(p['號碼']):02d} - {p['姓名']}"
    if p.get("類型") == TYPE_ANCHOR:
        return f"{base}  ⚓{int(p['等級分'])}"
    return base


def last_monday(today: date = None) -> date:
    """上週一（週一輸入上週成績時的預設對局週）"""
    today = today or date.today()
    return today - timedelta(days=today.weekday() + 7)
