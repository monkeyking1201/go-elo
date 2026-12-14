"""
試算表讀寫（主頁與匯入頁共用）
"""

import os
import time
from datetime import datetime

import streamlit as st
import gspread
from gspread.exceptions import APIError
from gspread.utils import rowcol_to_a1
from google.oauth2.service_account import Credentials
import pandas as pd

import elo_core as core

# ─── Google Sheets ───────────────────────────────────────────────────────────
SCOPE = [
    "https://spreadsheets.google.com/feeds",
    "https://www.googleapis.com/auth/drive",
]
SHEET_PLAYERS = "Players"
SHEET_HISTORY = "History"


@st.cache_resource
def get_gspread_client():
    if os.path.exists("credentials.json"):
        creds = Credentials.from_service_account_file("credentials.json", scopes=SCOPE)
    else:
        creds = Credentials.from_service_account_info(
            dict(st.secrets["gcp_service_account"]), scopes=SCOPE
        )
    return gspread.authorize(creds)


def open_spreadsheet():
    client = get_gspread_client()
    sid = st.secrets.get("spreadsheet_id", os.environ.get("SPREADSHEET_ID", ""))
    if not sid:
        st.error("❌ 請在 `.streamlit/secrets.toml` 中設定 `spreadsheet_id`")
        st.stop()
    return client.open_by_key(sid)


def api_call_with_retry(func, *args, retries=4, **kwargs):
    """遇到 API 速率限制時自動等待重試"""
    for attempt in range(retries):
        try:
            return func(*args, **kwargs)
        except APIError as e:
            if attempt == retries - 1:
                raise
            wait = 2 ** attempt  # 1s, 2s, 4s, 8s
            time.sleep(wait)


PLAYER_EXTRA_COLS = ["類型", "隊別"]
# History 原本 A–G 七欄（G 是輸入時間），新欄位接在後面，舊資料不受影響
HISTORY_HEADERS = ["勝者號碼", "勝者姓名", "勝者舊分", "敗者號碼", "敗者姓名", "敗者舊分",
                   "輸入時間", "對局週", "類型", "備註", "匯入鍵"]


def load_players() -> pd.DataFrame:
    ws = open_spreadsheet().worksheet(SHEET_PLAYERS)
    records = api_call_with_retry(ws.get_all_records)
    if not records:
        return pd.DataFrame(columns=["號碼", "姓名", "等級分"] + PLAYER_EXTRA_COLS)
    df = pd.DataFrame(records)
    df["號碼"] = df["號碼"].astype(int)
    df["等級分"] = df["等級分"].astype(int)
    for c in PLAYER_EXTRA_COLS:
        if c not in df.columns:
            df[c] = ""
        df[c] = df[c].fillna("").astype(str).str.strip()
    return df


def players_initialized(df: pd.DataFrame) -> bool:
    """選手表是否已有「類型」資料（沒有的話，所有人照舊版規則加減分）"""
    return "類型" in df.columns and (df["類型"] != "").any()


def ensure_headers(ws, wanted: list):
    """確保標題列含有 wanted 中的欄位（缺的補在最後），回傳 {欄名: 欄號(1-based)}"""
    hdrs = api_call_with_retry(ws.row_values, 1)
    changed = False
    for name in wanted:
        if name not in hdrs:
            hdrs.append(name)
            changed = True
    if changed:
        if ws.col_count < len(hdrs):
            api_call_with_retry(ws.resize, cols=len(hdrs))
        api_call_with_retry(ws.update, values=[hdrs], range_name=f"A1:{rowcol_to_a1(1, len(hdrs))}")
    return {h: i + 1 for i, h in enumerate(hdrs) if h}


# ─── 結算（一次讀、記憶體算、一次寫）─────────────────────────────────────────
def _per_game(v, n):
    return list(v) if isinstance(v, (list, tuple)) else [v] * n


def settle_matches(pairs: list, week, game_type, notes=None, keys=None):
    """
    pairs: [(勝者號碼, 敗者號碼), ...] 依序結算。
    week / game_type / notes / keys 可給單一值（整批共用）或與 pairs 等長的 list。
    keys 是正式賽匯入用的去重鍵，寫進 History 的「匯入鍵」欄。
    整批只讀 1 次選手表、寫 1 次 History、寫 1 次等級分欄，不再逐盤呼叫 API。
    """
    n = len(pairs)
    weeks, gtypes = _per_game(week, n), _per_game(game_type, n)
    notes, keys = _per_game(notes or "", n), _per_game(keys or "", n)
    ss = open_spreadsheet()
    players_ws = ss.worksheet(SHEET_PLAYERS)
    history_ws = ss.worksheet(SHEET_HISTORY)

    # 冪等保護（Muse 稽核）：有匯入鍵的盤，History 已經有同鍵、或同批重複的，一律略過不再計分
    if any(keys):
        hv = api_call_with_retry(history_ws.get_all_values)
        kc = hv[0].index("匯入鍵") if hv and "匯入鍵" in hv[0] else None
        done = {r[kc].strip() for r in hv[1:] if kc is not None and kc < len(r) and r[kc].strip()}
        keep = []
        for i, k in enumerate(keys):
            if k and k in done:
                continue
            if k:
                done.add(k)
            keep.append(i)
        if len(keep) < n:
            pairs = [pairs[i] for i in keep]
            weeks, gtypes = [weeks[i] for i in keep], [gtypes[i] for i in keep]
            notes, keys = [notes[i] for i in keep], [keys[i] for i in keep]
            n = len(pairs)
        if n == 0:
            return False, ["這些對局都已經結算過了，沒有重複計分"]

    records = api_call_with_retry(players_ws.get_all_records)
    df = pd.DataFrame(records)
    df["號碼"] = df["號碼"].astype(int)
    df["等級分"] = df["等級分"].astype(int)
    types = df["類型"].astype(str).str.strip() if "類型" in df.columns else pd.Series([""] * len(df))

    players = {
        int(r["號碼"]): {"name": str(r["姓名"]), "rating": int(r["等級分"]), "type": types.iloc[i]}
        for i, (_, r) in enumerate(df.iterrows())
    }
    try:
        results = core.settle(players, pairs)
    except (KeyError, ValueError) as e:
        return False, [str(e)]

    # 寫 History（一次）；新欄位依標題位置填，不假設固定欄號
    cols = ensure_headers(history_ws, HISTORY_HEADERS[6:])
    width = max(cols.values())
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    rows = []
    for r, wk, gt, note, key in zip(results, weeks, gtypes, notes, keys):
        row = [""] * width
        row[:6] = [r["w"], r["w_name"], r["old_w"], r["l"], r["l_name"], r["old_l"]]
        for name, val in [("輸入時間", ts), ("對局週", wk), ("類型", gt), ("備註", note), ("匯入鍵", key)]:
            row[cols[name] - 1] = val
        rows.append(row)
    api_call_with_retry(history_ws.append_rows, rows, value_input_option="RAW")

    # 寫等級分欄（一次，整欄覆寫）
    hdrs = api_call_with_retry(players_ws.row_values, 1)
    col = hdrs.index("等級分") + 1
    new_col = [[players[int(n)]["rating"]] for n in df["號碼"]]
    rng = f"{rowcol_to_a1(2, col)}:{rowcol_to_a1(len(df) + 1, col)}"
    api_call_with_retry(players_ws.update, values=new_col, range_name=rng)

    msgs = []
    for r in results:
        dw = r["new_w"] - r["old_w"]
        dl = r["new_l"] - r["old_l"]
        msgs.append(
            f"**{r['w_name']}** {r['old_w']} → **{r['new_w']}** ({dw:+d})　｜　"
            f"**{r['l_name']}** {r['old_l']} → **{r['new_l']}** ({dl:+d})"
            + ("　⚓ 代號分數固定" if r["w_anchor"] or r["l_anchor"] else "")
        )
    return True, msgs


# ─── 新增選手 ────────────────────────────────────────────────────────────────
def add_player(name: str, rating: int, ptype: str, team: str):
    ws = open_spreadsheet().worksheet(SHEET_PLAYERS)
    cols = ensure_headers(ws, ["號碼", "姓名", "等級分"] + PLAYER_EXTRA_COLS)
    records = api_call_with_retry(ws.get_all_records)
    names = {str(r["姓名"]).strip() for r in records}
    if name in names:
        return False, f"「{name}」已經在名單裡了"
    num = max([int(r["號碼"]) for r in records] or [0]) + 1
    row = [""] * max(cols.values())
    row[cols["號碼"] - 1] = num
    row[cols["姓名"] - 1] = name
    row[cols["等級分"] - 1] = int(rating)
    row[cols["類型"] - 1] = ptype
    row[cols["隊別"] - 1] = team
    api_call_with_retry(ws.append_row, row, value_input_option="USER_ENTERED")
    return True, f"已新增 {num:02d} - {name}（{ptype}，{rating} 分）"


def add_players(new_rows: list):
    """
    一次新增多位選手。new_rows: [{"姓名","等級分","類型","隊別"}]
    已存在的名字自動略過。回傳 {姓名: 號碼}（含原本就存在的）
    """
    ws = open_spreadsheet().worksheet(SHEET_PLAYERS)
    extra = ["定分依據"] if any(p.get("定分依據") for p in new_rows) else []
    cols = ensure_headers(ws, ["號碼", "姓名", "等級分"] + PLAYER_EXTRA_COLS + extra)
    records = api_call_with_retry(ws.get_all_records)
    name_to_num = {str(r["姓名"]).strip(): int(r["號碼"]) for r in records}
    num = max(name_to_num.values() or [0])
    rows = []
    for p in new_rows:
        nm = str(p["姓名"]).strip()
        if not nm or nm in name_to_num:
            continue
        num += 1
        name_to_num[nm] = num
        row = [""] * max(cols.values())
        row[cols["號碼"] - 1] = num
        row[cols["姓名"] - 1] = nm
        row[cols["等級分"] - 1] = int(p["等級分"])
        row[cols["類型"] - 1] = p.get("類型", core.TYPE_OPP)
        row[cols["隊別"] - 1] = p.get("隊別", "")
        if "定分依據" in cols:
            row[cols["定分依據"] - 1] = p.get("定分依據", "")
        rows.append(row)
    if rows:
        api_call_with_retry(ws.append_rows, rows, value_input_option="RAW")
    return name_to_num


def load_history_raw() -> list:
    """History 全部列（含標題），給匯入去重用"""
    ws = open_spreadsheet().worksheet(SHEET_HISTORY)
    return api_call_with_retry(ws.get_all_values)


# ─── 選手表初始化（補「類型」「隊別」欄）────────────────────────────────────
def apply_init(rows: list):
    """rows: [{"號碼","姓名","類型","隊別","建議等級分"}]，依號碼寫回"""
    ws = open_spreadsheet().worksheet(SHEET_PLAYERS)
    cols = ensure_headers(ws, ["號碼", "姓名", "等級分"] + PLAYER_EXTRA_COLS)
    records = api_call_with_retry(ws.get_all_records)
    by_num = {int(r["號碼"]): r for r in rows}
    n = len(records)
    for field in ["類型", "隊別"]:
        c = cols[field]
        vals = [[by_num.get(int(r["號碼"]), {}).get(field, r.get(field, ""))] for r in records]
        api_call_with_retry(ws.update, values=vals,
                            range_name=f"{rowcol_to_a1(2, c)}:{rowcol_to_a1(n + 1, c)}")
    # 等級分只改「表上有改動」的那幾格，其他人保留試算表當下的值（避免蓋掉剛結算的分數）
    c = cols["等級分"]
    for i, r in enumerate(records):
        s = by_num.get(int(r["號碼"]))
        if s and int(s["建議等級分"]) != int(s["目前等級分"]):
            api_call_with_retry(ws.update_cell, i + 2, c, int(s["建議等級分"]))


# ─── 排名賽 ──────────────────────────────────────────────────────────────────
SHEET_RANKING = "排名賽"


def _ranking_ws():
    import ranking_core as rc
    ss = open_spreadsheet()
    try:
        ws = ss.worksheet(SHEET_RANKING)
    except gspread.exceptions.WorksheetNotFound:
        ws = api_call_with_retry(ss.add_worksheet, title=SHEET_RANKING, rows=500, cols=len(rc.SHEET_COLS))
        api_call_with_retry(ws.update, values=[rc.SHEET_COLS], range_name="A1")
    return ws


def load_ranking() -> list:
    """排名賽全部列（dict）"""
    ws = _ranking_ws()
    return api_call_with_retry(ws.get_all_records)


def save_event(name: str, rows: list):
    """把某個賽事的所有列整批換成 rows，其他賽事不動（一次清空＋一次寫入）"""
    import ranking_core as rc
    ws = _ranking_ws()
    others = [r for r in api_call_with_retry(ws.get_all_records) if str(r["賽事"]) != name]
    allrows = others + rows
    values = [rc.SHEET_COLS] + [[r.get(c, "") for c in rc.SHEET_COLS] for r in allrows]
    api_call_with_retry(ws.clear)
    api_call_with_retry(ws.update, values=values, range_name="A1")


def latest_week() -> str:
    """History 裡最晚的「對局週」（用來檢查結算順序有沒有倒流）"""
    vals = load_history_raw()
    if not vals or "對局週" not in vals[0]:
        return ""
    k = vals[0].index("對局週")
    weeks = [r[k].strip() for r in vals[1:] if k < len(r) and r[k].strip()]
    return max(weeks) if weeks else ""


def history_keys() -> set:
    """History 裡所有匯入鍵（排名賽靠它判斷哪幾盤已結算）"""
    vals = load_history_raw()
    if not vals or "匯入鍵" not in vals[0]:
        return set()
    k = vals[0].index("匯入鍵")
    return {r[k].strip() for r in vals[1:] if k < len(r) and r[k].strip()}


# ─── 預測自動對答案（正式賽匯入後呼叫）────────────────────────────────────────
def autofill_predictions(results: list):
    """
    results: [{"date", "winner", "loser", "winner_num", "loser_num"}]（剛匯入的正式賽；號碼＝選手表號碼）
    在預測表 Matches 找「還沒填結果、日期相同（找不到再放寬 ±1 天）、雙方姓名相同」的預測，
    配對唯一才自動填；同一盤對到多筆預測、或一筆預測對到多盤，都列給教練手動確認（Muse 稽核意見）。
    回傳 (已填 list, 待確認 list)
    """
    from datetime import date as _d, timedelta
    import goratings as gr
    ss = open_spreadsheet()
    try:
        ws = ss.worksheet("Matches")
    except gspread.exceptions.WorksheetNotFound:
        return [], []
    vals = api_call_with_retry(ws.get_all_values)
    if not vals:
        return [], []
    h = vals[0]
    need = ["date", "taiwan_num", "taiwan_name", "opp_name", "actual_result"]
    if any(c not in h for c in need):
        return [], []
    ci = {c: h.index(c) for c in need}
    open_rows = []
    for i, r in enumerate(vals[1:], start=2):
        r = r + [""] * (len(h) - len(r))
        if r[ci["actual_result"]].strip():
            continue
        try:
            d = _d.fromisoformat(r[ci["date"]].strip()[:10])
        except ValueError:
            continue
        try:
            tw_num = int(r[ci["taiwan_num"]])
        except ValueError:
            tw_num = None
        open_rows.append({"row": i, "date": d, "tw_num": tw_num, "tw": gr.norm(r[ci["taiwan_name"]]),
                          "opp": gr.norm(r[ci["opp_name"]]),
                          "label": f"{r[ci['date']]} {r[ci['taiwan_name']]} vs {r[ci['opp_name']]}"})

    def same_game(o, g):
        # 台灣方用選手號碼對（Muse：不要只靠姓名），對手方用繁簡正規化後的姓名
        for tw_name, tw_num, opp in ((g["winner"], g.get("winner_num"), g["loser"]),
                                     (g["loser"], g.get("loser_num"), g["winner"])):
            tw_ok = (o["tw_num"] == tw_num) if (o["tw_num"] is not None and tw_num is not None) else (o["tw"] == gr.norm(tw_name))
            if tw_ok and o["opp"] == gr.norm(opp):
                return True
        return False

    def cands(g, slack):
        return [o for o in open_rows if same_game(o, g) and abs((o["date"] - g["date"]).days) <= slack]

    match = [cands(g, 0) for g in results]          # 每盤對到哪些預測（只有同一天才可能自動填）
    near = [cands(g, 1) if not m else [] for g, m in zip(results, match)]
    hits_per_row = {}
    for c in match:
        for o in c:
            hits_per_row[o["row"]] = hits_per_row.get(o["row"], 0) + 1
    filled, review = [], []
    for g, c, nr in zip(results, match, near):
        if not c:
            if nr:          # 只在 ±1 天找到：可能是連戰的另一盤，一律請教練確認
                review.append(f"{g['date']} {g['winner']} 勝 {g['loser']}：只找到日期差一天的預測"
                              f"（{'、'.join(o['label'] for o in nr)}），請到預測頁確認後手動填")
            continue
        if len(c) == 1 and hits_per_row[c[0]["row"]] == 1:          # 雙向唯一才自動填
            o = c[0]
            tw_won = (o["tw_num"] == g.get("winner_num")) if (o["tw_num"] is not None and g.get("winner_num") is not None) \
                else (gr.norm(g["winner"]) == o["tw"])
            res = "台灣選手勝" if tw_won else "對手勝"
            api_call_with_retry(ws.update_cell, o["row"], ci["actual_result"] + 1, res)
            filled.append(f"{o['label']} → {res}")
        else:
            review.append(f"{g['date']} {g['winner']} 勝 {g['loser']}：對到 {len(c)} 筆預測，"
                          "或同一筆預測對到多盤，請到預測頁手動填")
    return filled, review
