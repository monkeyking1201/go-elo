"""
正式賽匯入：解析「海峰棋院成績查詢」下載的 Excel，挑出我方對局、去重、替新對手定起始分。
不依賴 Streamlit / Google Sheets，可單獨測試。
"""

import re
from datetime import date, datetime, timedelta

import pandas as pd

import elo_core as core

DEFAULT_CUTOFF = date(2026, 12, 8)   # 這天以前的正式賽都已手動輸入過
COLS = {"年份": "y", "日期": "d", "大類": "c1", "小類": "c2", "賽名": "ev",
        "階段": "st", "執黑": "b", "執白": "w", "勝方": "win", "目數": "mv"}
MIN_DB_GAMES = 20      # 資料庫裡至少這麼多盤，才用回推分數當新對手的起始分（Muse：盤數少的噪音大）
FIT_MIN_GAMES = 30     # 換算尺度時，只用資料庫裡至少這麼多盤的選手
SUSPECT_DAYS = 21      # 手動輸入時間落在對局日後幾天內，視為可能已手動輸入


# ─── 解析 ───────────────────────────────────────────────────────────────────
def _norm_date(y, d):
    """年份 + 日期（12.08 / 12/08 / 2026/12/08 / Excel 日期 / 12.1 這種被轉成數字的）→ date"""
    if isinstance(d, (datetime, pd.Timestamp)):
        return d.date() if hasattr(d, "date") else d
    if isinstance(d, date):
        return d
    if isinstance(d, float):
        d = f"{d:.2f}"
    s = str(d).strip()
    nums = [int(x) for x in re.findall(r"\d+", s)]
    if len(nums) >= 3 and nums[0] > 1900:
        return date(nums[0], nums[1], nums[2])
    if len(nums) >= 2:
        if len(re.findall(r"\d+", s)[1]) == 1 and "." in s:   # "12.1" 其實是 12.10
            nums[1] *= 10
        return date(int(float(y)), nums[0], nums[1])
    raise ValueError(f"看不懂的日期：{y} {d}")


def parse_export(file) -> pd.DataFrame:
    """讀下載的 Excel（可能有很多分頁），回傳統一欄位的 DataFrame，依日期排序"""
    sheets = pd.read_excel(file, sheet_name=None, header=None, dtype=object)
    frames = []
    for _, raw in sheets.items():
        hdr_idx = next((i for i in range(min(10, len(raw)))
                        if "執黑" in [str(x).strip() for x in raw.iloc[i].tolist()]), None)
        if hdr_idx is None:
            continue
        df = raw.iloc[hdr_idx + 1:].copy()
        df.columns = [str(x).strip() for x in raw.iloc[hdr_idx].tolist()]
        df = df[[c for c in COLS if c in df.columns]].rename(columns=COLS)
        frames.append(df)
    if not frames:
        raise ValueError("檔案裡找不到「執黑／執白」欄，請確認是從成績查詢下載的比賽資料")
    df = pd.concat(frames, ignore_index=True)
    df = df.dropna(subset=["b", "w", "win"])
    for c in ["c1", "c2", "ev", "st", "b", "w", "win", "mv"]:
        if c in df.columns:
            df[c] = df[c].fillna("").astype(str).str.strip()
    df["date"] = [_norm_date(y, d) for y, d in zip(df["y"], df["d"])]
    df = df[(df["win"] == df["b"]) | (df["win"] == df["w"])]   # 和棋、無勝負略過
    df = df.sort_values(["date", "ev", "st"], kind="stable").reset_index(drop=True)
    # 同一天、同兩人、同賽名同階段下兩盤（加賽等）不能被當成重複：第二盤起加 #2、#3
    base = [game_key(r) for r in df.to_dict("records")]
    seen = {}
    keys = []
    for k in base:
        seen[k] = seen.get(k, 0) + 1
        keys.append(k if seen[k] == 1 else f"{k}#{seen[k]}")
    df["key"] = keys
    return df


def game_key(g: dict) -> str:
    return f"{g['date'].isoformat()}|{g['b']}|{g['w']}|{g.get('ev','')}|{g.get('st','')}|勝{g.get('win','')}"


# ─── 10 年資料回推分數 ──────────────────────────────────────────────────────
def db_ratings(df: pd.DataFrame, k: int = 16, start: int = 3000):
    """依時間順序跑一遍 Elo（新人前 20 盤 K 加倍），回傳 ({姓名: 分數}, {姓名: 盤數})"""
    R, N = {}, {}
    for b, w, win in zip(df["b"], df["w"], df["win"]):
        for p in (b, w):
            if p not in R:
                R[p], N[p] = float(start), 0
        sb = 1.0 if win == b else 0.0
        e = core.expected(R[b], R[w])
        kb = k * 2 if N[b] < 20 else k
        kw = k * 2 if N[w] < 20 else k
        R[b] += kb * (sb - e)
        R[w] -= kw * (sb - e)
        N[b] += 1
        N[w] += 1
    return R, N


def fit_scale(players: list, R: dict, N: dict):
    """
    用「兩邊都有的選手」做線性換算：我方分數 ≈ a + b × 資料庫分數。
    players: [{"姓名","等級分","類型"}]；代號不參與。
    回傳 (a, b, 用到的點 list)
    """
    pts = [(R[p["姓名"]], int(p["等級分"]), p["姓名"]) for p in players
           if p.get("類型") != core.TYPE_ANCHOR and N.get(p["姓名"], 0) >= FIT_MIN_GAMES]
    if len(pts) < 5:
        diffs = sorted(m - x for x, m, _ in pts) or [0]
        return float(diffs[len(diffs) // 2]), 1.0, pts
    xs = [x for x, _, _ in pts]
    ys = [y for _, y, _ in pts]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx if sxx else 1.0
    return my - b * mx, b, pts


# ─── 去重 ───────────────────────────────────────────────────────────────────
def history_index(hist_rows: list):
    """
    從 History 全部列（含標題）整理出：
      imported: 已匯入的匯入鍵集合
      manual:   手動輸入的 [{"w","l","date","note"}]
    """
    if not hist_rows:
        return set(), []
    hdr = hist_rows[0]
    k_col = hdr.index("匯入鍵") if "匯入鍵" in hdr else None
    n_col = hdr.index("備註") if "備註" in hdr else None
    imported, manual = set(), []
    for r in hist_rows[1:]:
        key = r[k_col].strip() if k_col is not None and k_col < len(r) else ""
        if key:
            imported.add(key)
            continue
        try:
            ts = r[6][:10] if len(r) > 6 else ""
            note = r[n_col].strip() if n_col is not None and n_col < len(r) else ""
            manual.append({"w": int(r[0]), "l": int(r[3]),
                           "date": date.fromisoformat(ts) if ts else None, "note": note})
        except (ValueError, IndexError):
            continue
    return imported, manual


def loose_key(d, b, w, win):
    return (d.isoformat() if hasattr(d, "isoformat") else str(d)[:10], frozenset((str(b), str(w))), str(win))


def loose_key_from_key(k: str):
    """匯入鍵「日期|黑|白|賽名|階段|勝X(#2)」→ 寬鬆鍵；看不懂就回 None"""
    parts = k.split("|")
    if len(parts) < 6 or not parts[5].startswith("勝"):
        return None
    return loose_key(parts[0], parts[1], parts[2], parts[5][1:].split("#")[0])


def match_manual(g, loser, by_name, manual, used):
    """
    找一列「還沒被配對過」的舊式手動紀錄對應這盤，找到就標記用掉（一對一）。
    回傳 "強"（同一勝負組合，或代號列的備註真名相同）/ "弱"（代號列、備註空白）/ None。
    強 → 預設不匯入；弱 → 預設匯入但請教練確認（Muse 第 2 輪意見）。
    """
    def num(n):
        p = by_name.get(n)
        return int(p["號碼"]) if p else None

    def is_anchor_num(x):
        return any(int(p["號碼"]) == x and p.get("類型") == core.TYPE_ANCHOR for p in by_name.values())

    wn, ln = num(g["win"]), num(loser)
    for i, m in enumerate(manual):
        if i in used or not m["date"] or not (g["date"] <= m["date"] <= g["date"] + timedelta(days=SUSPECT_DAYS)):
            continue
        hit = "強" if (wn is not None and ln is not None and (m["w"], m["l"]) == (wn, ln)) else None
        # 代號比對只用在「對手不在名單上」的對局：名單上有的人，教練不會用代號記他
        if not hit and wn is not None and ln is None and m["w"] == wn and is_anchor_num(m["l"]):
            hit = "強" if m["note"] == loser else ("弱" if m["note"] == "" else None)
        if not hit and ln is not None and wn is None and m["l"] == ln and is_anchor_num(m["w"]):
            hit = "強" if m["note"] == g["win"] else ("弱" if m["note"] == "" else None)
        if hit:
            used.add(i)
            return hit
    return None


# ─── 挑出要匯入的對局 ───────────────────────────────────────────────────────
def history_type(c2: str) -> str:
    return "交流" if c2 == "交流" else "正式"


def build_candidates(df: pd.DataFrame, players: list, hist_rows: list,
                     cutoff: date = DEFAULT_CUTOFF):
    """
    players: 選手表 [{"號碼","姓名","等級分","類型","隊別"}]
    回傳 (candidates, new_opponents, scale)
      candidates: 每盤一筆 dict，status = 新 / 已匯入 / 疑似已手動輸入 / 缺對手
      new_opponents: {姓名: {"建議分數","資料庫盤數","國內"}} 名單裡沒有、需要新增的人
      scale: (a, b, 用到的點)
    """
    by_name = {str(p["姓名"]).strip(): p for p in players}
    members = {n for n, p in by_name.items() if p.get("類型") == core.TYPE_MEMBER}
    if not members:   # 還沒初始化類型時，退回舊版號碼名單
        members = {n for n, p in by_name.items()
                   if int(p["號碼"]) in core.LEGACY_ELITE + core.LEGACY_NEW}

    R, N = db_ratings(df)
    a, b, pts = fit_scale(players, R, N)
    imported, manual = history_index(hist_rows)

    # 寬鬆比對：同一天、同兩人、同勝者就算同一盤（黑白、賽名、階段寫法不同也認得；
    # 例如交流賽先從預測表結算、之後行政人員又上傳到成績查詢）
    loose = {}
    for k in imported:
        lk = loose_key_from_key(k)
        if lk:
            loose[lk] = loose.get(lk, 0) + 1

    cands, new_opps = [], {}
    used = set()   # 已被配對掉的手動列（一對一，Muse 稽核意見）
    for g in df[df["date"] >= cutoff].to_dict("records"):
        if g["b"] not in members and g["w"] not in members:
            continue
        loser = g["w"] if g["win"] == g["b"] else g["b"]
        missing = [n for n in (g["b"], g["w"]) if n not in by_name]
        for n in missing:
            if n not in new_opps:
                n_db = N.get(n, 0)
                new_opps[n] = {
                    "建議分數": round(a + b * R[n]) if n_db >= MIN_DB_GAMES else None,
                    "資料庫盤數": n_db,
                    # 國際賽裡資料庫盤數很少的人，多半是外國選手 → 預設請教練指定代號
                    "國內": g["c1"] != "國際" or n_db >= MIN_DB_GAMES,
                }
        status = "新"
        lk = loose_key(g["date"], g["b"], g["w"], g["win"])
        if g["key"] in imported:
            status = "已匯入"
            if loose.get(lk):
                loose[lk] -= 1
        elif loose.get(lk):
            status = "已匯入"
            loose[lk] -= 1
        else:
            hit = match_manual(g, loser, by_name, manual, used)
            if hit == "強":
                status = "疑似已手動輸入"
            elif hit == "弱":
                status = "請確認（可能已用代號輸入）"
        cands.append({
            "key": g["key"], "date": g["date"], "week": core.week_monday(g["date"]),
            "c1": g["c1"], "c2": g["c2"], "ev": g["ev"], "st": g["st"],
            "b": g["b"], "w": g["w"], "winner": g["win"], "loser": loser,
            "missing": missing, "status": status,
        })
    return cands, new_opps, (a, b, pts)
