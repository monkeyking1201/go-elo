"""
勝負預測系統 — Elo 勝率分析與對局追蹤（Google Sheets 版）
"""

import os, uuid, time, math
from datetime import date, datetime

import streamlit as st
import gspread
from gspread.exceptions import APIError
from google.oauth2.service_account import Credentials
import pandas as pd

import goratings as gr
import batch_core as bc
import predict_model as pm

# ─── Page Config ──────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="勝負預測", page_icon="🎯",
    layout="wide", initial_sidebar_state="collapsed",
)
st.markdown("""
<style>
.main .block-container{max-width:1300px!important;padding:2rem 3rem!important;}
h1{font-size:2.2rem!important;font-weight:900!important;}
h3{font-size:1.3rem!important;font-weight:800!important;}
.stButton>button{height:52px!important;font-size:1rem!important;font-weight:700!important;border-radius:12px!important;width:100%!important;}
div[data-baseweb="select"]>div:first-child{min-height:58px!important;border-radius:12px!important;font-size:19px!important;padding:0 16px!important;}
div[data-baseweb="select"] span{font-size:19px!important;}
ul[data-baseweb="menu"] li{min-height:52px!important;font-size:19px!important;}
.stSelectbox>label,.stTextInput>label,.stNumberInput>label,.stCheckbox>label,.stRadio>label{font-size:1rem!important;font-weight:700!important;}
.stNumberInput input,.stTextInput input{font-size:1.15rem!important;height:58px!important;}
.prob-box{text-align:center;border-radius:16px;padding:22px 12px;font-size:3.4rem;font-weight:900;line-height:1.1;}
.prob-label{font-size:.95rem;font-weight:600;margin-bottom:4px;color:#555;}
</style>
""", unsafe_allow_html=True)

# ─── 常數 ─────────────────────────────────────────────────────────────────────
SCOPE = ["https://spreadsheets.google.com/feeds", "https://www.googleapis.com/auth/drive"]

# birth_year 加在最後，確保舊資料欄位位置不變
OPPONENT_HDRS = ["id","name","nationality","rating","is_estimate","created_at","birth_year",
                 "gr_id","gr_rating","gr_date","rating_note"]   # goratings 欄位放最後
MATCH_HDRS    = [
    "id","date","event","taiwan_num","taiwan_name","taiwan_rating",
    "opp_id","opp_name","opp_nationality","opp_rating","opp_is_estimate",
    "time_control","base_win_prob","system_win_prob",
    "my_prediction","actual_result","created_at",
    "taiwan_birth_year","opp_birth_year",   # 新增，放最後
    "my_prob","pre_game","start_time",      # 五檔信心（台灣選手勝率）、是否賽前預測、開賽時間
    "category","rating_correction","source",# 國內／國際／觀察、預測時的校正分數、怎麼進來的（手動／批次）
    "claude_prob","muse_prob","model_version","locked_at",  # AI 預測比賽：Claude 模型、Muse 判斷（都是我方／甲方勝率%）
]
CONF_LEVELS = [(15, "對手穩勝"), (35, "對手偏勝"), (50, "五五波"), (65, "台灣偏勝"), (85, "台灣穩勝")]
SETTINGS_HDRS    = ["key","value"]
DEFAULT_SETTINGS = {"compression_one": 0.85, "compression_both": 0.75}
AGE_BRACKETS     = ["25歲以下","25–29","30–34","35–39","40–44","45歲以上"]

# ─── Google Sheets 連線 ───────────────────────────────────────────────────────
def api_retry(func, *args, retries=4, **kwargs):
    for attempt in range(retries):
        try:
            return func(*args, **kwargs)
        except APIError:
            if attempt == retries - 1: raise
            time.sleep(2 ** attempt)

@st.cache_resource
def get_gs_client():
    if os.path.exists("credentials.json"):
        creds = Credentials.from_service_account_file("credentials.json", scopes=SCOPE)
    else:
        creds = Credentials.from_service_account_info(dict(st.secrets["gcp_service_account"]), scopes=SCOPE)
    return gspread.authorize(creds)

def open_ss():
    sid = st.secrets.get("spreadsheet_id", os.environ.get("SPREADSHEET_ID",""))
    if not sid:
        st.error("❌ 未設定 spreadsheet_id"); st.stop()
    return get_gs_client().open_by_key(sid)

def get_ws(name, headers):
    ss = open_ss()
    try:
        return ss.worksheet(name)
    except gspread.WorksheetNotFound:
        ws = ss.add_worksheet(title=name, rows=1000, cols=26)
        api_retry(ws.append_row, headers)
        return ws

def ensure_col(ws, col_name):
    """在工作表標題列加入缺少的欄位；若欄數不足先 resize 再寫入。"""
    hdrs = api_retry(ws.row_values, 1)
    if col_name not in hdrs:
        target = len(hdrs) + 1
        try:
            # 先擴充工作表欄數，避免 update_cell 超界
            api_retry(ws.resize, rows=1000, cols=max(target, 26))
        except Exception:
            pass
        try:
            api_retry(ws.update_cell, 1, target, col_name)
        except Exception:
            pass  # 若仍失敗則靜默跳過，birth_year 欄不會出現在舊資料中

def ensure_cols(ws, names):
    """一次補齊標題列缺的欄位（只讀一次標題列），回傳最新標題列。Google 每分鐘讀寫次數有上限，批次存檔要省著用"""
    hdrs = api_retry(ws.row_values, 1)
    missing = [c for c in names if c not in hdrs]
    if missing:
        new = hdrs + missing
        cc = ws.col_count() if callable(ws.col_count) else ws.col_count
        if cc < len(new):
            api_retry(ws.resize, cols=max(len(new), 26))
        api_retry(ws.update, values=[new], range_name="A1")
        hdrs = new
    return hdrs


def _clear_data_caches():
    """只清對局、對手的快取（不要清掉 goratings 排名，否則下一次重跑又要整份重抓重寫）"""
    for f in ("load_matches", "load_opponents"):
        fn = globals().get(f)
        if fn is not None and hasattr(fn, "clear"):
            fn.clear()


# ─── 資料讀取 ─────────────────────────────────────────────────────────────────
@st.cache_data(ttl=30)
def load_opponents():
    ws = get_ws("Opponents", OPPONENT_HDRS[:6])
    ensure_col(ws, "birth_year")
    rows = api_retry(ws.get_all_records)
    for r in rows:
        r["is_estimate"] = str(r.get("is_estimate","")).upper() == "TRUE"
        r["rating"]      = int(r.get("rating") or 0)
        r["birth_year"]  = int(r.get("birth_year") or 0)
    return rows

@st.cache_data(ttl=30)
def load_matches():
    ws = get_ws("Matches", MATCH_HDRS[:17])
    ensure_col(ws, "taiwan_birth_year")
    ensure_col(ws, "opp_birth_year")
    rows = api_retry(ws.get_all_records)
    for i, r in enumerate(rows):
        r["_row"] = i + 2                                  # 試算表列號（標題是第 1 列）；修訂紀錄用
        r["opp_is_estimate"]   = str(r.get("opp_is_estimate","")).upper() == "TRUE"
        r["actual_result"]     = r["actual_result"] if r.get("actual_result") else None
        for k in ["taiwan_rating","opp_rating"]:
            r[k] = int(r.get(k) or 0)
        for k in ["base_win_prob","system_win_prob"]:
            r[k] = float(r.get(k) or 0)
        for k in ["taiwan_birth_year","opp_birth_year"]:
            r[k] = int(r.get(k) or 0)
        r["category"] = str(r.get("category") or "").strip() or ("國內" if r.get("opp_nationality") == "台灣" else "國際")
        # 五檔信心：舊紀錄沒有 → None（不算 Brier，只算命中率）
        for k in ("my_prob", "claude_prob", "muse_prob"):
            r[k] = float(r[k]) if str(r.get(k, "")).strip() not in ("", "None") else None
        # 是否賽前預測：舊紀錄只有日期，「建立日早於對局日」才算賽前；同一天的分不清賽前賽後，不列入比較
        pg = str(r.get("pre_game", "")).strip().upper()
        r["pre_game"] = (pg == "TRUE") if pg in ("TRUE", "FALSE") else str(r.get("created_at", ""))[:10] < str(r.get("date", ""))
    return rows

@st.cache_data(ttl=60)
def load_settings():
    ws   = get_ws("PredSettings", SETTINGS_HDRS)
    rows = api_retry(ws.get_all_records)
    cfg  = DEFAULT_SETTINGS.copy()
    for r in rows:
        if r.get("key") in cfg:
            cfg[r["key"]] = float(r["value"])
    return cfg

@st.cache_data(ttl=60)
def load_taiwan_players():
    sid = st.secrets.get("spreadsheet_id", os.environ.get("SPREADSHEET_ID",""))
    if not sid:
        return pd.DataFrame(columns=["號碼","姓名","等級分","birth_year"])
    try:
        ws = get_gs_client().open_by_key(sid).worksheet("Players")
        df = pd.DataFrame(api_retry(ws.get_all_records))
        df["號碼"]  = df["號碼"].astype(int)
        df["等級分"] = df["等級分"].astype(int)
        if "birth_year" in df.columns:
            df["birth_year"] = pd.to_numeric(df["birth_year"], errors="coerce").fillna(0).astype(int)
        else:
            df["birth_year"] = 0
        return df
    except Exception as e:
        st.warning(f"⚠️ 無法讀取選手資料：{e}")
        return pd.DataFrame(columns=["號碼","姓名","等級分","birth_year"])

# ─── 資料寫入 ─────────────────────────────────────────────────────────────────
def append_opponent(opp):
    ws = get_ws("Opponents", OPPONENT_HDRS[:6])
    for c in OPPONENT_HDRS[6:]:
        ensure_col(ws, c)
    hdrs = api_retry(ws.row_values, 1)
    vals = {**opp, "is_estimate": str(opp["is_estimate"]), "birth_year": opp.get("birth_year") or ""}
    api_retry(ws.append_row, [vals.get(h, "") for h in hdrs])
    st.cache_data.clear()


# ─── goratings 快取（伺服器每天抓一次；抓不到就用試算表裡上次存的，並標出日期）──
GR_CACHE_HDRS = ["id","name_zh","name_en","sex","cc","rating","rank","fetched"]

@st.cache_data(ttl=6 * 3600, show_spinner="讀取 goratings 排名…")
def load_goratings():
    """回傳 (players, 資料日期, 是否為備份)。來源依序：goratings → 台灣鏡像站 go.vks.tw → 試算表裡上次的備份"""
    today = date.today().isoformat()
    ws = get_ws("GoRatingsCache", GR_CACHE_HDRS)
    try:
        try:
            players = gr.fetch_all()
        except Exception:
            players = gr.fetch_vks()
        api_retry(ws.clear)
        api_retry(ws.resize, rows=len(players) + 10, cols=len(GR_CACHE_HDRS))
        api_retry(ws.update, values=[GR_CACHE_HDRS] + [[p["id"], p["name_zh"], p["name_en"], p["sex"],
                  p["cc"], p["rating"], p["rank"], today] for p in players], range_name="A1")
        return players, today, False
    except Exception:
        rows = api_retry(ws.get_all_records)
        players = [{**r, "id": str(r["id"]), "rating": int(r["rating"]), "name_zh": gr.repair(str(r["name_zh"])),
                    "name_en": str(r["name_en"]), "sex": gr.repair(str(r.get("sex", "")))} for r in rows]
        return players, (str(rows[0]["fetched"]) if rows else ""), True

@st.cache_data(ttl=7 * 86400, show_spinner=False)
def gr_birth_year(pid):
    try:
        return gr.fetch_birth_year(pid)
    except Exception:
        return None


def _apply_gr_pick(p, offset, fetched):
    """按「帶入」時執行：把 goratings 資料填進新建對手的表單"""
    by = gr_birth_year(p["id"])
    st.session_state["new_name"] = gr.display_name(p)
    nat = gr.CC_NAME.get(p["cc"], "其他")
    st.session_state["new_nat"] = nat if nat in ["中國","韓國","日本","台灣"] else "其他"
    st.session_state["new_rating"] = int(p["rating"]) + int(offset)
    st.session_state["new_est"] = False
    if by:
        st.session_state["new_by"] = int(by)
    st.session_state["gr_pick"] = {"gr_id": p["id"], "gr_rating": int(p["rating"]), "gr_date": fetched,
                                   "rating_note": f"goratings {p['rating']}" + (f" {'+' if offset >= 0 else ''}{offset}（換算）" if offset else ""),
                                   "by_found": bool(by)}

def update_opponent_row(opp_id, rating, nationality, is_estimate, birth_year):
    ws      = get_ws("Opponents", OPPONENT_HDRS[:6])
    ensure_col(ws, "birth_year")
    headers = api_retry(ws.row_values, 1)
    ids     = api_retry(ws.col_values, 1)
    for i, val in enumerate(ids):
        if val == opp_id:
            row = i + 1
            api_retry(ws.update_cell, row, headers.index("rating")      + 1, rating)
            api_retry(ws.update_cell, row, headers.index("nationality") + 1, nationality)
            api_retry(ws.update_cell, row, headers.index("is_estimate") + 1, str(is_estimate))
            if "birth_year" in headers:
                api_retry(ws.update_cell, row, headers.index("birth_year") + 1, birth_year or "")
            st.cache_data.clear()
            return

def delete_opponent_row(opp_id):
    ws  = get_ws("Opponents", OPPONENT_HDRS[:6])
    ids = api_retry(ws.col_values, 1)
    for i, val in enumerate(ids):
        if val == opp_id:
            api_retry(ws.delete_rows, i + 1)
            st.cache_data.clear()
            return

def append_rows_bulk(sheet, base_hdrs, all_hdrs, records, defaults=None):
    """多列一次寫入：開一次工作表、補一次欄位、append_rows 一次"""
    if not records:
        return
    ws = get_ws(sheet, base_hdrs)
    hdrs = ensure_cols(ws, all_hdrs)
    rows = [[{**(defaults or {}), **r}.get(h, "") for h in hdrs] for r in records]
    api_retry(ws.append_rows, rows, value_input_option="RAW")
    _clear_data_caches()


def append_match(m):
    ws = get_ws("Matches", MATCH_HDRS[:17])
    for c in MATCH_HDRS[17:]:
        ensure_col(ws, c)
    hdrs = api_retry(ws.row_values, 1)
    vals = {**m, "opp_is_estimate": str(m["opp_is_estimate"]), "actual_result": "",
            "taiwan_birth_year": m.get("taiwan_birth_year") or "", "opp_birth_year": m.get("opp_birth_year") or ""}
    api_retry(ws.append_row, [vals.get(h, "") for h in hdrs])
    st.cache_data.clear()

def fill_match_result(match_id, result):
    ws      = get_ws("Matches", MATCH_HDRS[:17])
    headers = api_retry(ws.row_values, 1)
    if "actual_result" not in headers: return
    col = headers.index("actual_result") + 1
    ids = api_retry(ws.col_values, 1)
    for i, val in enumerate(ids):
        if val == match_id:
            api_retry(ws.update_cell, i + 1, col, result)
            st.cache_data.clear()
            return

@st.cache_data(ttl=30)
def load_revisions():
    """修訂紀錄 → {match_id 或 "row:列號": [修訂過的欄位…]}。工作表還沒建就回空的"""
    try:
        ws = open_ss().worksheet("修訂紀錄")
    except gspread.WorksheetNotFound:
        return {}
    out = {}
    for r in api_retry(ws.get_all_records):
        key = str(r.get("match_id") or "").strip() or (f"row:{r.get('Matches列')}" if str(r.get("Matches列", "")).strip() else "")
        if key:
            f = str(r.get("欄位", "")).strip()
            out.setdefault(key, [])
            if f and f not in out[key]:
                out[key].append(f)
    return out


def save_revisions(items):
    """賽前修訂：Matches 只改那幾格（一次 batch_update），再把每筆寫進「修訂紀錄」（一次 append_rows）"""
    ws = get_ws("Matches", MATCH_HDRS[:17])
    hdrs = ensure_cols(ws, MATCH_HDRS)
    ids = api_retry(ws.col_values, 1)
    stamp = bc.now_tw().strftime("%Y-%m-%d %H:%M")
    data, logs = [], []
    for it in items:
        if it["match_id"] not in ids:
            raise RuntimeError(f"預測表找不到這盤（id {it['match_id']}），可能剛被改過，請重新整理再試")
        row = ids.index(it["match_id"]) + 1
        data.append({"range": gspread.utils.rowcol_to_a1(row, hdrs.index(it["field"]) + 1), "values": [[it["new"]]]})
        logs.append([stamp, it["date"], it["event"], it["a"], it["b"], it["field"], it["old"], it["new"],
                     it["reason"], it["by"], row, it["match_id"]])
    api_retry(ws.batch_update, data, value_input_option="RAW")
    lw = get_ws("修訂紀錄", bc.REV_HDRS)
    lh = ensure_cols(lw, bc.REV_HDRS)
    api_retry(lw.append_rows, [[dict(zip(bc.REV_HDRS, l)).get(h, "") for h in lh] for l in logs], value_input_option="RAW")
    _clear_data_caches()
    load_revisions.clear()


def save_settings(c1, c2):
    ws = get_ws("PredSettings", SETTINGS_HDRS)
    api_retry(ws.clear)
    api_retry(ws.append_row, SETTINGS_HDRS)
    api_retry(ws.append_row, ["compression_one",  c1])
    api_retry(ws.append_row, ["compression_both", c2])
    st.cache_data.clear()

# ─── Elo 計算 ─────────────────────────────────────────────────────────────────
def calc_win_prob(r_tw, r_opp, opp_is_est, tw_is_est=False, settings=None):
    if settings is None: settings = DEFAULT_SETTINGS
    base = 1 / (1 + 10 ** ((r_opp - r_tw) / 400))
    if opp_is_est and tw_is_est: coeff = settings["compression_both"]
    elif opp_is_est or tw_is_est: coeff = settings["compression_one"]
    else: coeff = 1.0
    adj = 0.5 + (base - 0.5) * coeff if coeff < 1.0 else base
    return round(base * 100, 1), round(adj * 100, 1)

def prob_color(p):
    if p >= 65: return "#16a34a"
    if p >= 55: return "#65a30d"
    if p >= 45: return "#ca8a04"
    if p >= 35: return "#ea580c"
    return "#dc2626"

def prob_bg(p):
    if p >= 65: return "#f0fdf4"
    if p >= 55: return "#f7fee7"
    if p >= 45: return "#fefce8"
    if p >= 35: return "#fff7ed"
    return "#fff1f2"

# ─── 年齡分析 helpers ─────────────────────────────────────────────────────────
def age_bracket(age):
    if age < 25: return "25歲以下"
    if age < 30: return "25–29"
    if age < 35: return "30–34"
    if age < 40: return "35–39"
    if age < 45: return "40–44"
    return "45歲以上"

def build_age_records(completed):
    """每場對局拆成兩筆（台灣選手 + 對手），回傳 list of dict"""
    records = []
    for m in completed:
        try:
            yr = int(m["date"][:4])
        except Exception:
            continue
        tw_wins = m["actual_result"] == "台灣選手勝"
        # base_win_prob = 未修正的台灣勝率
        base_p = float(m.get("base_win_prob") or m.get("system_win_prob") or 50) / 100

        tw_by = int(m.get("taiwan_birth_year") or 0)
        if tw_by > 0:
            tw_age = yr - tw_by
            if 10 <= tw_age <= 70:
                records.append({
                    "side":        "台灣選手",
                    "name":        m["taiwan_name"],
                    "age_bracket": age_bracket(tw_age),
                    "predicted":   base_p,
                    "actual":      1 if tw_wins else 0,
                })

        opp_by = int(m.get("opp_birth_year") or 0)
        if opp_by > 0:
            opp_age = yr - opp_by
            if 10 <= opp_age <= 70:
                records.append({
                    "side":        "對手",
                    "name":        m["opp_name"],
                    "age_bracket": age_bracket(opp_age),
                    "predicted":   1 - base_p,
                    "actual":      0 if tw_wins else 1,
                })
    return records

def build_diff_records(completed):
    """回傳有雙方年齡的對局，用於表二（年齡差分析）"""
    records = []
    for m in completed:
        try:
            yr = int(m["date"][:4])
        except Exception:
            continue
        tw_by  = int(m.get("taiwan_birth_year") or 0)
        opp_by = int(m.get("opp_birth_year") or 0)
        if tw_by <= 0 or opp_by <= 0:
            continue
        diff    = (yr - tw_by) - (yr - opp_by)   # 台灣年齡 − 對手年齡
        tw_wins = m["actual_result"] == "台灣選手勝"
        base_p  = float(m.get("base_win_prob") or m.get("system_win_prob") or 50) / 100
        records.append({"diff": diff, "tw_win": 1 if tw_wins else 0, "base_p": base_p})
    return records

def diff_bracket(d):
    if d < -10: return "< −10"
    if d <  -5: return "−10 ~ −6"
    if d <   0: return "−5 ~ −1"
    if d ==  0: return "同齡"
    if d <=  5: return "+1 ~ +5"
    if d <= 10: return "+6 ~ +10"
    return "> +10"

DIFF_BRACKETS = ["< −10","−10 ~ −6","−5 ~ −1","同齡","+1 ~ +5","+6 ~ +10","> +10"]

# ─── HTML Table CSS ───────────────────────────────────────────────────────────
TABLE_CSS = (
    "<style>"
    ".ptbl-wrap{max-width:960px;margin:0 auto;border-radius:14px;overflow:hidden;box-shadow:0 4px 20px rgba(0,0,0,.08);}"
    ".ptbl{width:100%;border-collapse:collapse;font-size:17px;}"
    ".ptbl thead tr{background:#1e293b;color:#fff;}"
    ".ptbl thead th{padding:13px 16px;text-align:left;font-weight:700;}"
    ".ptbl thead th.c{text-align:center;}"
    ".ptbl tbody tr:nth-child(odd) td{background:#fff;}"
    ".ptbl tbody tr:nth-child(even) td{background:#f3f6fd;}"
    ".ptbl tbody tr:hover td{background:#dbeafe!important;}"
    ".ptbl td{padding:12px 16px;border-bottom:1px solid #e2e8f0;}"
    ".ptbl td.c{text-align:center;}"
    ".pos{color:#16a34a;font-weight:700;}"
    ".neg{color:#dc2626;font-weight:700;}"
    ".badge-win{background:#dcfce7;color:#166534;border-radius:8px;padding:3px 10px;font-weight:700;}"
    ".badge-lose{background:#fee2e2;color:#991b1b;border-radius:8px;padding:3px 10px;font-weight:700;}"
    "</style>"
)

# ═══════════════════════════════════════════════════════════════════════════════
#  載入資料
# ═══════════════════════════════════════════════════════════════════════════════
settings   = load_settings()
opponents  = load_opponents()
matches    = load_matches()
df_players = load_taiwan_players()

player_opts = (
    [f"{int(r['號碼']):02d} - {r['姓名']}" for _, r in df_players.sort_values("號碼").iterrows()]
    if not df_players.empty else []
)

st.title("🎯 勝負預測系統")

@st.cache_data(ttl=600)
def _claude_locks():
    """v1 上網站前，Claude 在賽前另外鎖定（有時間戳）的數字"""
    out = {}
    try:
        _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _p = next((x for x in (os.path.join(_root, "model", "claude_locks.csv"), os.path.join(_root, "claude_locks.csv")) if os.path.isfile(x)))
        df = pd.read_csv(_p)
        for _, l in df.iterrows():
            out[(str(l["date"]), gr.norm(l["a"]), gr.norm(l["b"]))] = float(l["claude_prob"])
    except Exception:
        pass
    return out


def claude_eff(m):
    """這盤算 Claude 的哪個數字：v0（只是 Elo 的複本）不算，改用場外鎖定的；都沒有就是 None"""
    if str(m.get("model_version", "")).startswith("v0") or not m.get("model_version"):
        return _claude_locks().get((str(m["date"])[:10], gr.norm(m["taiwan_name"]), gr.norm(m["opp_name"])))
    return m.get("claude_prob")


tab_upcoming, tab_new, tab_batch, tab_pending, tab_stats, tab_opps, tab_cfg = st.tabs(
    ["🔮 賽前預測","📝 新增對局","📥 批次新增","⏳ 待填結果","📊 統計","👥 對手庫","⚙️ 設定"]
)

# ═══════════════════════════════════════════════════════════════════════════════
#  Tab：賽前預測（還沒有結果的盤，三方勝率一起看）
# ═══════════════════════════════════════════════════════════════════════════════
with tab_upcoming:
    st.markdown("#### 🔮 賽前預測")
    _today = bc.now_tw().date().isoformat()
    _up = [m for m in matches if m["actual_result"] is None and str(m.get("date", ""))[:10] >= _today]
    try:
        _revs = load_revisions()
    except Exception:
        _revs = {}
    if not _up:
        st.info("目前沒有即將開賽、已鎖定預測的對局。每晚 21:31 排程會把隔天的對局送進來。")
    else:
        _scope = st.radio("範圍", ["全部", "台灣相關", "觀察組"], horizontal=True, key="up_scope")
        if _scope == "台灣相關":
            _up = [m for m in _up if m.get("category") != "觀察"]
        elif _scope == "觀察組":
            _up = [m for m in _up if m.get("category") == "觀察"]
        def _pct(x):
            return f"{x:.0f}%" if x is not None else "—"
        rows_up = []
        for m in sorted(_up, key=lambda x: (str(x["date"]), str(x.get("start_time", "")))):
            elo, cl, mu = m["system_win_prob"], claude_eff(m), m.get("muse_prob")
            vals = [v for v in (elo, cl, mu) if v is not None]
            rows_up.append({
                "日期": str(m["date"])[:10], "開賽": m.get("start_time", ""), "賽事": m["event"],
                "甲方": f"{m['taiwan_name']}", "乙方": f"{m['opp_name']}",
                "類別": m.get("category", ""),
                "📐 Elo": _pct(elo), "🤖 Claude": _pct(cl), "🧚 Muse": _pct(mu),
                "看好": (m["taiwan_name"] if sum(vals) / len(vals) >= 50 else m["opp_name"]) if vals else "",
                "分歧": f"{max(vals) - min(vals):.0f}" if len(vals) > 1 else "",
                "賽前修訂": ("✏️ " + "、".join(_revs.get(m["id"], []) or _revs.get(f"row:{m.get('_row')}", [])))
                            if (_revs.get(m["id"]) or _revs.get(f"row:{m.get('_row')}")) else "",
            })
        st.dataframe(pd.DataFrame(rows_up), hide_index=True, use_container_width=True)
        st.caption("勝率都是「甲方」贏的機率；有台灣選手的盤，甲方就是台灣選手。「分歧」＝三方最高和最低差幾個百分點，越大代表大家看法越不同。"
                   "賽前鎖定後只能在開賽前用「📥 批次新增 → ✏️ 賽前修訂」改，改過的標 ✏️，原值記在試算表「修訂紀錄」；"
                   "賽後對答案的成績在「📊 統計」最上面。")

# ═══════════════════════════════════════════════════════════════════════════════
#  Tab：批次新增（每日排程助手送賽程用；教練也可以貼）
# ═══════════════════════════════════════════════════════════════════════════════
with tab_batch:
    if "batch_msg" in st.session_state:
        st.success(st.session_state.pop("batch_msg"))
    st.markdown("#### 📥 批次新增預測")
    st.caption("每行一盤：日期｜賽事｜我方（甲方）｜對手（乙方）｜讀秒制（選填，預設慢棋）｜開賽時間（選填，預設 12:00）｜Muse 給甲方的勝率（選填）。"
               "有台灣選手的，台灣選手當我方；兩邊都是外國選手的記為「觀察組」，用 goratings 原始分。"
               "系統自動算 Elo 與 Claude 模型勝率，連同 Muse 的勝率一起鎖定存檔。")
    batch_text = st.text_area("賽程", key="batch_text", height=180,
                              placeholder="2026-12-21｜霸王賽循環圈第1輪｜陳映嘉｜陳威廷｜慢棋｜10:00\n12/18｜棋仙戰32強｜許皓鋐｜一力遼")
    if batch_text.strip():
        _gp, _gd, _gb = load_goratings()
        corr, corr_pairs = gr.team_offset(_gp, df_players.to_dict("records"))
        rows = bc.parse_lines(batch_text, bc.now_tw().date())
        rows = bc.resolve(rows, df_players.to_dict("records"), opponents, _gp, corr)
        existing = {bc.dedup_key(date.fromisoformat(str(m["date"])[:10]), m["taiwan_name"], m["opp_name"])
                    for m in matches if str(m.get("date", ""))[:10]}
        now = bc.now_tw()          # 台灣時間（伺服器是 UTC）
        preview = []
        for r in rows:
            if not r["error"] and bc.dedup_key(r["date"], r["me_name"], r["opp_name"]) in existing:
                r["error"] = "已經有這盤的預測（同日同兩人），略過"
            if r["error"]:
                preview.append({"行": r["line"], "狀態": "⚠️ " + r["error"], "內容": r["raw"]})
                continue
            base_p, adj_p = calc_win_prob(r["me_rating"], r["opp_rating"] + r["corr"], r["opp_est"], settings=settings)
            r["base_p"], r["adj_p"] = base_p, adj_p
            r["pre"] = bc.is_pre_game(r["date"], r["start"], now)
            r["claude_p"], r["claude_v"] = pm.claude_prob(adj_p, r["me_name"], r["opp_name"], r.get("me_id", ""), r.get("opp_id", ""))
            preview.append({"行": r["line"], "狀態": "✅" + ("" if r["pre"] else "（已過開賽時間：記為賽後補登）"),
                            "日期": r["date"].isoformat(), "賽事": r["event"], "我方／甲方": f"{r['me_name']} {r['me_rating']}",
                            "對手／乙方": f"{r['opp_name']} {r['opp_rating']}" + (f"（+{r['corr']} 校正）" if r["corr"] else ""),
                            "來源": r["opp_source"], "類別": r["category"], "Elo": f"{adj_p}%",
                            "Claude": f"{r['claude_p']}%", "Muse": f"{r['muse']:g}%" if r.get("muse") is not None else "—"})
        st.dataframe(pd.DataFrame(preview), hide_index=True, use_container_width=True)
        st.caption(f"國際賽校正：外國對手 +{corr}（用 {len(corr_pairs)} 位兩邊都有的台灣選手取中位數，只用在預測，等級分不變）")
        ok_rows = [r for r in rows if not r["error"]]
        if ok_rows and st.button(f"💾 新增這 {len(ok_rows)} 盤", type="primary", key="btn_batch_save"):
            saved, new_ids, new_opps, new_matches = 0, {}, [], []
            for r in ok_rows:
                if r.get("gr") is not None and r["gr"]["id"] in new_ids:   # 同一批裡同一位新對手只建一次
                    r["opp_id"] = new_ids[r["gr"]["id"]]
                elif r.get("gr") is not None:          # 第一次出現的外國對手：順便存進對手庫
                    g = r["gr"]
                    new_id = str(uuid.uuid4())
                    new_ids[g["id"]] = new_id
                    new_opps.append({"id": new_id, "name": r["opp_name"], "nationality": r["opp_nat"],
                                     "rating": r["opp_rating"], "is_estimate": "False",
                                     "birth_year": gr_birth_year(g["id"]) or "", "created_at": date.today().isoformat(),
                                     "gr_id": g["id"], "gr_rating": g["rating"], "gr_date": _gd,
                                     "rating_note": f"goratings {g['rating']}（批次新增）"})
                    r["opp_id"] = new_id
                new_matches.append({
                    "id": str(uuid.uuid4()), "date": r["date"].isoformat(), "event": r["event"],
                    "taiwan_num": r["me_num"], "taiwan_name": r["me_name"], "taiwan_rating": r["me_rating"],
                    "opp_id": r["opp_id"], "opp_name": r["opp_name"], "opp_nationality": r["opp_nat"],
                    "opp_rating": r["opp_rating"], "opp_is_estimate": str(r["opp_est"]),
                    "time_control": r["time_control"], "base_win_prob": r["base_p"], "system_win_prob": r["adj_p"],
                    "my_prediction": "", "my_prob": "", "actual_result": "", "pre_game": str(r["pre"]).upper(),
                    "start_time": (r["start"] or bc.DEFAULT_START).strftime("%H:%M"),
                    "created_at": now.strftime("%Y-%m-%d %H:%M"),
                    "category": r["category"], "rating_correction": r["corr"], "source": "批次",
                    "opp_birth_year": r.get("opp_by") or "", "taiwan_birth_year": "",
                    "claude_prob": r["claude_p"], "muse_prob": r["muse"] if r.get("muse") is not None else "",
                    "model_version": r["claude_v"], "locked_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                })
                saved += 1
            append_rows_bulk("Opponents", OPPONENT_HDRS[:6], OPPONENT_HDRS, new_opps)
            append_rows_bulk("Matches", MATCH_HDRS[:17], MATCH_HDRS, new_matches)
            st.session_state.pop("batch_text", None)
            st.session_state["batch_msg"] = f"✅ 已新增 {saved} 盤預測，已鎖定存檔"
            st.rerun()

    # ── 批次填賽果（排程助手隔天對答案用；只填還沒結果、同日同兩人唯一對上的盤）──
    st.divider()
    st.markdown("#### 🏁 批次填賽果")
    if "batch_res_msg" in st.session_state:
        st.success(st.session_state.pop("batch_res_msg"))
    st.caption("每行一盤：日期｜甲｜乙｜勝者姓名（甲乙順序不拘）。只填預測表裡還沒有結果、同一天同兩人唯一對上的盤；對不上的列出來不填。")
    res_text = st.text_area("賽果", key="batch_res_text", height=120, placeholder="2026-12-15｜一力遼｜井山裕太｜一力遼")
    if res_text.strip():
        res_rows = bc.parse_results(res_text, bc.now_tw().date())
        plan = bc.match_results(res_rows, matches)
        st.dataframe(pd.DataFrame([{"行": x["line"], "狀態": x["note"]} for x in plan]), hide_index=True, use_container_width=True)
        todo = [x for x in plan if x["match_id"]]
        if todo and st.button(f"💾 填入這 {len(todo)} 盤結果", type="primary", key="btn_batch_res"):
            for x in todo:
                fill_match_result(x["match_id"], x["result"])
            st.session_state.pop("batch_res_text", None)
            st.session_state["batch_res_msg"] = f"✅ 已填入 {len(todo)} 盤結果"
            st.rerun()

    # ── 賽前修訂（開賽前改 Muse 勝率、開賽時間、讀秒；只改那一格，原值記到「修訂紀錄」）──
    st.divider()
    st.markdown("#### ✏️ 賽前修訂")
    if "batch_rev_msg" in st.session_state:
        st.success(st.session_state.pop("batch_rev_msg"))
    st.caption("每行一盤：日期｜甲｜乙｜欄位｜新值｜原因｜修訂者（選填）。欄位只能是 muse_prob、start_time、time_control。"
               "只改還沒有賽果、還沒到開賽時間（台灣時間）的盤；甲乙順序不拘，跟表上相反時 muse_prob 會自動換成 100−新值。"
               "先看預覽，按 ✅ 才存：只改那一格，同時在「修訂紀錄」加一列（原值、新值、時間）。")
    rev_text = st.text_area("修訂", key="batch_rev_text", height=120,
                            placeholder="2026-12-21｜楊昕潔｜陳威廷｜muse_prob｜45｜查棋士研究室近況後修訂\n"
                                        "2026-12-21｜陳映嘉｜盧鈺樺｜start_time｜13:00｜賽程改期")
    if rev_text.strip():
        rev_plan = bc.plan_revisions(bc.parse_revisions(rev_text, bc.now_tw().date()), matches, bc.now_tw())
        st.dataframe(pd.DataFrame([{"行": x["line"], "狀態": x["note"], "原因": x["reason"]} for x in rev_plan]),
                     hide_index=True, use_container_width=True)
        rev_ok = [x for x in rev_plan if x["ok"]]
        if rev_ok and st.button(f"✅ 存這 {len(rev_ok)} 筆修訂", type="primary", key="btn_batch_rev"):
            try:
                save_revisions(rev_ok)
            except Exception as e:
                st.error(f"❌ 沒有存成功：{e}")
            else:
                st.session_state.pop("batch_rev_text", None)
                st.session_state["batch_rev_msg"] = f"✅ 已修訂 {len(rev_ok)} 格，原值已記到「修訂紀錄」"
                st.rerun()

# ═══════════════════════════════════════════════════════════════════════════════
#  Tab 1：新增對局
# ═══════════════════════════════════════════════════════════════════════════════
with tab_new:
    col_tw, col_opp = st.columns(2, gap="large")
    tw_num, tw_rating, tw_name, tw_by = None, None, None, 0

    with col_tw:
        st.markdown("### 🇹🇼 台灣選手")
        if not player_opts:
            st.error("無法讀取選手資料")
        else:
            tw_sel = st.selectbox(
                "選擇台灣選手", [None] + player_opts,
                format_func=lambda x: "── 請選擇 ──" if x is None else x, key="tw_sel"
            )
            if tw_sel:
                tw_num  = int(tw_sel.split(" - ")[0])
                tw_row  = df_players[df_players["號碼"] == tw_num].iloc[0]
                tw_rating = int(tw_row["等級分"])
                tw_name   = str(tw_row["姓名"])
                tw_by     = int(tw_row.get("birth_year", 0))
                age_str   = f"（{date.today().year - tw_by} 歲）" if tw_by > 0 else ""
                st.metric("目前等級分", tw_rating, age_str if age_str else None)

    opp_data = None
    with col_opp:
        st.markdown("### 🌏 對手")
        opp_mode = st.radio("", ["從對手庫選取","新建對手"], horizontal=True, key="opp_mode")

        if opp_mode == "從對手庫選取":
            if not opponents:
                st.info("對手庫是空的，請切換到「新建對手」")
            else:
                opp_labels = [
                    f"{o['name']} ({o['nationality']})  {o['rating']}{'*' if o['is_estimate'] else ''}"
                    for o in opponents
                ]
                idx = st.selectbox("選擇對手", range(len(opp_labels)),
                                   format_func=lambda i: opp_labels[i], key="opp_sel")
                opp_data = opponents[idx]
                age_info = f"（{date.today().year - opp_data['birth_year']} 歲）" if opp_data.get("birth_year", 0) > 0 else "（年齡未填）"
                est_tag  = "（估計值）" if opp_data["is_estimate"] else ""
                st.metric("對手等級分", f"{opp_data['rating']}{est_tag}", age_info)
                if opp_data.get("gr_id"):
                    try:
                        _gp, _gd, _ = load_goratings()
                        _now = next((p for p in _gp if p["id"] == str(opp_data["gr_id"])), None)
                        if _now and _now["rating"] != opp_data["rating"]:
                            st.caption(f"參考：goratings 目前 {_now['rating']}（{_gd}），對手庫存的是 {opp_data['rating']}。"
                                       "對手庫分數不會自動被改，要更新請到「對手庫」手動改。")
                    except Exception:
                        pass
        else:
            # ── 從 goratings 搜尋 ──
            gr_players, gr_date_s, gr_backup = load_goratings()
            gr_off = 0   # 教練決定：外國選手直接用 goratings 分數，不換算
            st.markdown("**🔍 從 goratings 搜尋**")
            q = st.text_input("輸入姓名：繁體、簡體、英文都可以", key="gr_q", placeholder="例：柯潔、申真諝、Ichiriki")
            if gr_backup:
                st.warning(f"今天連不到 goratings，使用 {gr_date_s or '之前'} 的備份資料")
            if q:
                found = gr.search(gr_players, q)
                if not found:
                    st.info("goratings 找不到這個名字（可能不在活躍排名裡），請在下面手動填，並勾「估計值」")
                else:
                    known = {str(o.get("gr_id")) for o in opponents if o.get("gr_id")}
                    labels = [f"{p['name_zh']}　{p['name_en']}｜{gr.CC_NAME.get(p['cc'], p['cc'])}{p['sex']}｜"
                              f"goratings {p['rating']}（第 {p['rank']} 名）"
                              + ("　⚠️ 對手庫已有" if p["id"] in known else "") for p in found]
                    pick = st.radio("請確認是哪一位（同名時看國籍和分數）", range(len(found)),
                                    format_func=lambda i: labels[i], key="gr_pick_idx")
                    st.button("⬇️ 帶入這位", key="btn_gr_fill", on_click=_apply_gr_pick,
                              args=(found[pick], gr_off, gr_date_s))
            st.caption(f"外國選手直接使用 goratings 分數（資料日期 {gr_date_s}）")
            if st.session_state.get("gr_pick"):
                gp = st.session_state["gr_pick"]
                st.success(f"已帶入：{gp['rating_note']}" + ("" if gp["by_found"] else "；goratings 沒有出生年，請手動補"))
            st.markdown("---")
            nc1, nc2 = st.columns(2)
            with nc1:
                new_name = st.text_input("姓名", key="new_name")
                new_nat  = st.selectbox("國籍", ["中國","韓國","日本","台灣","其他"], key="new_nat")
                new_by   = st.number_input("出生年份", 1960, 2015, 1995, 1, key="new_by",
                                           help="例：1990。不確定可留預設，之後在對手庫補填")
            with nc2:
                new_rating = st.number_input("等級分", 1000, 5000, 3000, 10, key="new_rating")
                new_est    = st.checkbox("等級分為估計值", key="new_est")

            if st.button("💾 儲存並使用此對手", key="btn_save_opp"):
                if not new_name.strip():
                    st.error("請填入對手姓名")
                else:
                    gp = st.session_state.get("gr_pick") or {}
                    note = gp.get("rating_note", "")
                    if gp and int(new_rating) != gp["gr_rating"] + gr_off:
                        note += f"｜教練改為 {int(new_rating)}"
                    opp_data = {
                        "id": str(uuid.uuid4()),
                        "name": new_name.strip(),
                        "nationality": new_nat,
                        "rating": int(new_rating),
                        "is_estimate": new_est,
                        "birth_year": int(new_by),
                        "created_at": date.today().isoformat(),
                        "gr_id": gp.get("gr_id", ""), "gr_rating": gp.get("gr_rating", ""),
                        "gr_date": gp.get("gr_date", ""), "rating_note": note or "手動輸入",
                    }
                    try:
                        append_opponent(opp_data)
                        st.session_state.pop("gr_pick", None)
                        st.success(f"✅ 已儲存：{opp_data['name']}")
                        st.rerun()
                    except Exception as e:
                        st.error(f"儲存失敗：{e}")

    # ── 勝率顯示 ──
    st.markdown("---")
    if tw_rating and opp_data:
        base_p, adj_p = calc_win_prob(tw_rating, opp_data["rating"], opp_data["is_estimate"], False, settings)
        color, bg = prob_color(adj_p), prob_bg(adj_p)
        pc1, pc2, pc3 = st.columns([1,1,2])
        with pc1:
            st.markdown('<p class="prob-label">📊 Elo 基準勝率</p>', unsafe_allow_html=True)
            st.markdown(f'<div class="prob-box" style="background:#f0f9ff;color:#0369a1">{base_p}%</div>', unsafe_allow_html=True)
        with pc2:
            lbl = "（含估計修正）" if opp_data["is_estimate"] else "（無修正）"
            st.markdown(f'<p class="prob-label">🎯 系統預測 {lbl}</p>', unsafe_allow_html=True)
            st.markdown(f'<div class="prob-box" style="background:{bg};color:{color}">{adj_p}%</div>', unsafe_allow_html=True)
        with pc3:
            diff = tw_rating - opp_data["rating"]
            st.markdown("<br><br>", unsafe_allow_html=True)
            st.markdown(f"分差：**{'+' if diff>=0 else ''}{diff}**（台灣 {tw_rating} vs 對手 {opp_data['rating']}）")
            if opp_data["is_estimate"]:
                st.caption(f"對手等級分為估計值，係數 ×{settings['compression_one']} 壓縮")

        st.markdown("### 📋 對局資料")
        mc1, mc2, mc3 = st.columns(3)
        with mc1: match_date  = st.date_input("日期", value=bc.now_tw().date(), key="match_date")
        with mc2: match_event = st.text_input("賽事名稱", placeholder="例：三星杯預選", key="match_event")
        with mc3: time_ctrl   = st.selectbox("用時制度", ["慢棋","快棋","超快棋"], key="time_ctrl")
        conf = st.select_slider("📌 我的預測（台灣選手勝率）", options=[v for v, _ in CONF_LEVELS], value=50,
                                format_func=lambda v: f"{dict(CONF_LEVELS)[v]}（{v}%）", key="my_conf")
        my_pred = "台灣選手勝" if conf > 50 else ("對手勝" if conf < 50 else "五五波")
        start_t = st.time_input("開賽時間", value=datetime.strptime("10:00", "%H:%M").time(), step=1800, key="start_t")
        is_pre = bc.now_tw() < datetime.combine(match_date, start_t)
        if not is_pre:
            st.warning("已經過了開賽時間：這筆會標成「賽後補登」，不列入三方比較（避免知道結果後才預測）。")
        st.caption("存檔後預測就鎖定，系統會記下存檔時間，之後不能修改。")

        if st.button("💾 儲存對局預測", type="primary", key="btn_save_match"):
            if not match_event.strip():
                st.error("請填入賽事名稱")
            else:
                _cp = pm.claude_prob(adj_p, tw_name, opp_data["name"], "", "GR:" + str(opp_data.get("gr_id", "")) if opp_data.get("gr_id") else "")
                rec = {
                    "id": str(uuid.uuid4()),
                    "date": match_date.isoformat(),
                    "event": match_event.strip(),
                    "taiwan_num": tw_num,
                    "taiwan_name": tw_name,
                    "taiwan_rating": tw_rating,
                    "opp_id": opp_data.get("id",""),
                    "opp_name": opp_data["name"],
                    "opp_nationality": opp_data["nationality"],
                    "opp_rating": opp_data["rating"],
                    "opp_is_estimate": opp_data["is_estimate"],
                    "time_control": time_ctrl,
                    "base_win_prob": base_p,
                    "system_win_prob": adj_p,
                    "my_prediction": my_pred,
                    "my_prob": conf,
                    "pre_game": str(is_pre).upper(),
                    "start_time": start_t.strftime("%H:%M"),
                    "created_at": bc.now_tw().strftime("%Y-%m-%d %H:%M"),
                    "claude_prob": _cp[0], "model_version": _cp[1],
                    "locked_at": bc.now_tw().strftime("%Y-%m-%d %H:%M:%S"),
                    "taiwan_birth_year": tw_by if tw_by > 0 else "",
                    "opp_birth_year": opp_data.get("birth_year") or "",
                }
                try:
                    append_match(rec)
                    st.success(f"✅ {tw_name} vs {opp_data['name']}｜系統預測 {adj_p}%｜我：{dict(CONF_LEVELS)[conf]}（{conf}%）")
                except Exception as e:
                    st.error(f"儲存失敗：{e}")
    else:
        st.info("請先選擇台灣選手與對手，系統即會計算勝率")

# ═══════════════════════════════════════════════════════════════════════════════
#  Tab 2：待填結果
# ═══════════════════════════════════════════════════════════════════════════════
with tab_pending:
    pending = [m for m in matches if m["actual_result"] is None]
    if not pending:
        st.success("✅ 所有對局皆已填入結果！")
    else:
        st.markdown(f"#### ⏳ 尚有 **{len(pending)}** 筆待填結果")
        for m in sorted(pending, key=lambda x: x["date"], reverse=True):
            with st.expander(f"📅 {m['date']}　{m['event']}　{m['taiwan_name']} vs {m['opp_name']}"):
                c1, c2, c3 = st.columns(3)
                _obs = m.get("category") == "觀察"
                c1.markdown(f"**{'甲方' if _obs else '台灣'}：** {m['taiwan_name']} ({m['taiwan_rating']})")
                c2.markdown(f"**對手：** {m['opp_name']} ({m['opp_nationality']}) {m['opp_rating']}{'*' if m['opp_is_estimate'] else ''}")
                _mine = f"{m['my_prob']:.0f}%" if m.get("my_prob") is not None else m["my_prediction"]
                c3.markdown(f"**系統預測：** {m['system_win_prob']}%　｜　**我：** {_mine}")
                _opts = [f"甲：{m['taiwan_name']} 勝", f"乙：{m['opp_name']} 勝"] if _obs else ["台灣選手勝", "對手勝"]
                _pick = st.radio("實際結果", _opts, horizontal=True, key=f"res_{m['id']}")
                result_choice = ["台灣選手勝", "對手勝"][_opts.index(_pick)]
                if st.button("✅ 確認填入", key=f"confirm_{m['id']}"):
                    try:
                        fill_match_result(m["id"], result_choice)
                        st.success("已記錄！"); st.rerun()
                    except Exception as e:
                        st.error(f"更新失敗：{e}")

# ═══════════════════════════════════════════════════════════════════════════════
#  Tab 3：統計
# ═══════════════════════════════════════════════════════════════════════════════
with tab_stats:
    completed_all = [m for m in matches if m["actual_result"]]

    # ── AI 預測比賽：基準 Elo vs Claude vs Muse（同一批賽前鎖定的盤）──
    import math
    _rows = []
    for m in completed_all:
        if not m.get("pre_game"):
            continue
        _rows.append({**m, "claude_eff": claude_eff(m)})
    _ai = pd.DataFrame(_rows)
    st.markdown("### 🏆 目前誰比較準")
    if _ai.empty:
        st.info("還沒有賽前鎖定、已有結果的盤。排程每晚送進來、隔天對完答案後，這裡就會開始累積。")
    else:
        _ai["y"] = (_ai["actual_result"] == "台灣選手勝").astype(int)
        for c in ("system_win_prob", "claude_eff", "muse_prob"):
            _ai[c] = pd.to_numeric(_ai[c], errors="coerce")
        _ai["ens_a"] = (_ai["claude_eff"] + _ai["muse_prob"]) / 2
        _ai["ens_b"] = (_ai["claude_eff"] + _ai["system_win_prob"]) / 2
        WHO = [("📐 Elo", "system_win_prob"), ("🤖 Claude", "claude_eff"), ("🧚 Muse", "muse_prob")]
        _sc = st.radio("範圍", ["全部", "台灣相關", "觀察組"], horizontal=True, key="ai_scope")
        d = _ai if _sc == "全部" else _ai[(_ai["category"] != "觀察") if _sc == "台灣相關" else (_ai["category"] == "觀察")]
        common = d.dropna(subset=[c for _, c in WHO])
        if common.empty:
            st.info("這個範圍還沒有三方都有預測的盤。")
        else:
            y = common["y"].values
            br = {lbl: float((((common[c] / 100) - y) ** 2).mean()) for lbl, c in WHO}
            err = pd.DataFrame({lbl: (common[c] / 100 - y).abs() for lbl, c in WHO}).round(6)
            _best = err.eq(err.min(axis=1), axis=0)            # 每盤誤差最小的是誰（可能不只一位）
            _solo = _best.sum(axis=1) == 1                    # 只有一位最接近才算給他；平手不算給任何人
            closest = _best[_solo].idxmax(axis=1).value_counts()
            n_tie = int((~_solo).sum())
            ranking = sorted(br, key=br.get)
            cols = st.columns(len(WHO))
            for i, lbl in enumerate(ranking):
                cols[i].metric(("🥇 " if i == 0 else "") + lbl, f"{br[lbl]:.3f}",
                               help="平均誤差分數（Brier），越低越準；每盤都說五五波＝0.250")
                cols[i].caption(f"最接近答案 {int(closest.get(lbl, 0))} 次")
            n = len(common)
            st.caption(f"三方都有賽前預測的 {n} 盤。Brier 越低越準。"
                       + (f"「最接近答案」只算單獨最接近的盤；有 {n_tie} 盤兩方以上一樣接近（多半是 Claude 找不到選手、直接用 Elo 的數字），不算給任何人。" if n_tie else "")
                       + ("盤數還很少，只看得出方向，不能下結論；我們事先約定 1,000 盤（或差距在統計上確定）才算定案。" if n < 1000 else ""))
            with st.expander("詳細數字（含兩種平均、Log loss、命中率）"):
                def _score(p, yy):
                    p = (p.clip(1, 99) / 100); yy = yy.astype(int)
                    return {"盤數": len(p), "Brier": round(float(((p - yy) ** 2).mean()), 3),
                            "Log loss": round(float((-(yy * p.map(math.log) + (1 - yy) * (1 - p).map(math.log))).mean()), 3),
                            "命中率": f"{((p > .5) == yy.astype(bool)).mean()*100:.0f}%"}
                det = [{"預測者": lbl, **_score(common[c], common["y"])} for lbl, c in
                       WHO + [("平均A（Claude＋Muse）", "ens_a"), ("平均B（Claude＋Elo）", "ens_b")]]
                det.append({"預測者": "🎯 射飛鏢（全猜五五波）", "盤數": n, "Brier": 0.25, "Log loss": 0.693, "命中率": "—"})
                st.dataframe(pd.DataFrame(det), hide_index=True, use_container_width=True)
                st.caption("Log loss 是事先約定的主指標（對「很有把握卻猜錯」罰得更重），Brier 為輔。"
                           f"Claude 目前用的模型：{pm.model_info()['version']}（分數資料到 {pm.model_info()['built']}）。")
            with st.expander("每一盤"):
                per = common[["date", "event", "taiwan_name", "opp_name", "actual_result", "system_win_prob", "claude_eff", "muse_prob"]].copy()
                per["actual_result"] = [m_t if r == "台灣選手勝" else m_o for r, m_t, m_o in zip(per["actual_result"], per["taiwan_name"], per["opp_name"])]
                per.columns = ["日期", "賽事", "甲方", "乙方", "勝者", "📐 Elo", "🤖 Claude", "🧚 Muse"]
                st.dataframe(per.sort_values("日期", ascending=False), hide_index=True, use_container_width=True)
    st.divider()

    completed = [m for m in completed_all if m.get("category") != "觀察"]   # 下面的舊統計只看台灣選手

    if not completed:
        st.info("尚無已完成對局")
    else:
        df_c = pd.DataFrame(completed)
        df_c["tw_win"]      = (df_c["actual_result"] == "台灣選手勝").astype(int)
        df_c["sys_pred_tw"] = df_c["system_win_prob"] > 50
        df_c["my_pred_tw"]  = df_c["my_prediction"] == "台灣選手勝"
        df_c["sys_correct"] = df_c["sys_pred_tw"] == df_c["tw_win"].astype(bool)
        df_c["my_correct"]  = (df_c["my_pred_tw"] == df_c["tw_win"].astype(bool)).where(df_c["my_prediction"].isin(["台灣選手勝", "對手勝"]))
        df_c["brier"]       = ((df_c["system_win_prob"] / 100) - df_c["tw_win"]) ** 2
        df_c["rating_diff"] = df_c["taiwan_rating"] - df_c["opp_rating"]
        n = len(df_c)

        df_c["mine"] = df_c["my_prediction"].isin(["台灣選手勝", "對手勝", "五五波"])
        pre = df_c[df_c["pre_game"]]

        # ── 電腦預測準確度（主角）──
        st.markdown("### 🤖 電腦預測準不準")
        if pre.empty:
            st.info("還沒有賽前預測、已有結果的對局")
        else:
            def _acc(d):
                return {"盤數": len(d),
                        "命中率": f"{((d['system_win_prob'] > 50) == d['tw_win'].astype(bool)).mean()*100:.1f}%",
                        "Brier": f"{(((d['system_win_prob'] / 100) - d['tw_win']) ** 2).mean():.3f}",
                        "我方實際勝率": f"{d['tw_win'].mean()*100:.1f}%",
                        "電腦預測平均勝率": f"{d['system_win_prob'].mean():.1f}%"}
            acc_rows = [{"類別": "全部", **_acc(pre)}]
            for cat in ["國內", "國際"]:
                d = pre[pre["category"] == cat]
                if len(d):
                    acc_rows.append({"類別": cat, **_acc(d)})
            st.dataframe(pd.DataFrame(acc_rows), hide_index=True, use_container_width=True)
            st.caption("Brier 越低越準（0.25 等於每盤都說五五波）。「預測平均勝率」和「實際勝率」差很多，代表電腦系統性高估或低估我方。"
                       f"賽後補登或時間不明的 {len(df_c) - len(pre)} 盤不列入。")

        # ── 我 vs 電腦（只看我有押的盤）──
        mine = pre[pre["mine"]]
        if len(mine):
            st.markdown("### 🧑 我 vs 電腦（只算我有押的盤）")
            hit_set = mine[mine["my_prediction"] != "五五波"]
            bri_set = mine[mine["my_prob"].notna()]
            hit = lambda pred_tw, d: f"{(pred_tw == d['tw_win'].astype(bool)).mean()*100:.1f}%" if len(d) else "—"
            bri = lambda p, d: f"{(((p / 100) - d['tw_win']) ** 2).mean():.3f}" if len(d) else "—"
            st.dataframe(pd.DataFrame([
                {"": "🧑 我", "命中率": hit(hit_set["my_prediction"] == "台灣選手勝", hit_set), "Brier": bri(bri_set["my_prob"], bri_set)},
                {"": "🤖 電腦", "命中率": hit(hit_set["system_win_prob"] > 50, hit_set), "Brier": bri(bri_set["system_win_prob"], bri_set)},
                {"": "🎯 射飛鏢", "命中率": "50%（期望值）" if len(hit_set) else "—", "Brier": "0.250" if len(bri_set) else "—"},
            ]), hide_index=True, use_container_width=True)
            st.caption(f"命中率：{len(hit_set)} 盤；Brier：{len(bri_set)} 盤（有五檔信心的）。兩邊用同一批盤比。")

        # ── 基本指標 ──
        st.markdown("### 基本指標")
        if n < 5: st.caption(f"⚠️ 目前 {n} 筆，建議 10 筆以上才穩定")
        sc1,sc2,sc3,sc4,sc5 = st.columns(5)
        sc1.metric("總對局數", n)
        sc2.metric("台灣實際勝率", f"{df_c['tw_win'].mean()*100:.1f}%")
        sc3.metric("系統準確率", f"{df_c['sys_correct'].mean()*100:.1f}%")
        sc4.metric("我的準確率", f"{df_c['my_correct'].mean()*100:.1f}%" if df_c["my_correct"].notna().any() else "—")
        sc5.metric("Brier Score", f"{df_c['brier'].mean():.3f}", help="越低越準")

        # ── 分歧盤 ──
        diverge = df_c[(df_c["sys_pred_tw"] != df_c["my_pred_tw"]) & df_c["my_prediction"].isin(["台灣選手勝", "對手勝"])]
        st.markdown("### 🔑 分歧盤分析")
        if len(diverge) == 0:
            st.info("目前無分歧盤")
        else:
            div_sys = diverge["sys_correct"].mean() * 100
            div_my  = diverge["my_correct"].mean() * 100
            dc1,dc2,dc3 = st.columns(3)
            dc1.metric("分歧盤數", len(diverge))
            dc2.metric("系統命中率", f"{div_sys:.1f}%")
            dc3.metric("我的命中率", f"{div_my:.1f}%")
            if div_sys > div_my + 5: st.info("📈 分歧盤中系統較準")
            elif div_my > div_sys + 5: st.success("🧠 分歧盤中你的直覺較準！")
            else: st.caption("差距不大，繼續累積資料")

        # ── 校準表 ──
        st.markdown("### 校準表")
        bins    = list(range(0,110,10))
        bin_lbl = [f"{b}–{b+10}%" for b in bins[:-1]]
        df_c["prob_bin"] = pd.cut(df_c["system_win_prob"], bins=bins, labels=bin_lbl, include_lowest=True)
        calib = df_c.groupby("prob_bin", observed=True).agg(
            盤數=("tw_win","count"), 預測均值=("system_win_prob","mean"), 實際勝率=("tw_win","mean"),
        ).reset_index().rename(columns={"prob_bin":"勝率區間"})
        c_html = TABLE_CSS + '<div class="ptbl-wrap"><table class="ptbl"><thead><tr>'
        for col in ["勝率區間","盤數","預測均值","實際勝率"]:
            c_html += f'<th{"" if col=="勝率區間" else " class=c"}>{col}</th>'
        c_html += "</tr></thead><tbody>"
        for i,row in calib.iterrows():
            if row["盤數"]==0: continue
            bg = "#fff" if i%2==0 else "#f3f6fd"
            c_html += (f'<tr style="background:{bg}"><td>{row["勝率區間"]}</td>'
                       f'<td class="c">{row["盤數"]}</td>'
                       f'<td class="c">{row["預測均值"]:.1f}%</td>'
                       f'<td class="c"><strong>{row["實際勝率"]*100:.1f}%</strong></td></tr>')
        c_html += "</tbody></table></div>"
        st.html(c_html)

        # ── 分差對照表 ──
        st.markdown("### 分差對照表")
        gap_breaks = [-9999,-300,-150,-75,0,75,150,300,9999]
        gap_labels = ["<−300","−300~−150","−150~−75","−75~0","0~75","75~150","150~300",">300"]
        midpoints  = [-350,-225,-112,-37,37,112,225,350]
        df_c["diff_bin"] = pd.cut(df_c["rating_diff"], bins=gap_breaks, labels=gap_labels, include_lowest=True)
        gap = df_c.groupby("diff_bin", observed=True).agg(
            盤數=("tw_win","count"), 實際勝率=("tw_win","mean"),
        ).reset_index().rename(columns={"diff_bin":"分差"})
        mid_map = {lab: mid for lab,mid in zip(gap_labels,midpoints)}
        g_html = TABLE_CSS + '<div class="ptbl-wrap"><table class="ptbl"><thead><tr>'
        for col in ["分差（台灣－對手）","盤數","實際勝率","Elo 理論值"]:
            g_html += f'<th{"" if "分差" in col else " class=c"}>{col}</th>'
        g_html += "</tr></thead><tbody>"
        for i,row in gap.iterrows():
            if row["盤數"]==0: continue
            bg   = "#fff" if i%2==0 else "#f3f6fd"
            theo = round(1/(1+10**(-mid_map.get(str(row["分差"]),0)/400))*100,1)
            g_html += (f'<tr style="background:{bg}"><td>{row["分差"]}</td>'
                       f'<td class="c">{row["盤數"]}</td>'
                       f'<td class="c"><strong>{row["實際勝率"]*100:.1f}%</strong></td>'
                       f'<td class="c" style="color:#64748b">{theo}%</td></tr>')
        g_html += "</tbody></table></div>"
        st.html(g_html)

        # ══ 年齡分析 ══════════════════════════════════════════════════════════
        st.markdown("### 年齡分析")
        age_records  = build_age_records(completed)
        diff_records = build_diff_records(completed)

        if not age_records:
            st.info(
                "尚無年齡資料。在「對手庫」編輯對手時填入出生年份，"
                "之後新增的對局即會自動記錄，年齡分析表才會啟用。"
            )
        else:
            # ── 表一：絕對年齡表現 ──
            st.markdown("#### 表一：絕對年齡表現")
            st.caption(
                "每場對局拆成兩筆（台灣選手＋對手），按當時年齡分組。"
                "Elo 預測勝率一律使用**未修正原始分**。"
                "偏離值 = 實際勝率 − 預測勝率；負值表示該年齡層實際弱於 Elo 預測。"
            )
            df_ar = pd.DataFrame(age_records)
            df_ar["age_bracket"] = pd.Categorical(df_ar["age_bracket"], categories=AGE_BRACKETS, ordered=True)
            t1 = df_ar.groupby("age_bracket", observed=False).agg(
                count=("actual","count"),
                pred=("predicted","mean"),
                actual=("actual","mean"),
            ).reset_index()
            t1["deviation"] = t1["actual"] - t1["pred"]
            t1 = t1[t1["count"] > 0]

            t1_html = TABLE_CSS + '<div class="ptbl-wrap"><table class="ptbl"><thead><tr>'
            for col in ["年齡層","對局筆數","Elo 預測勝率","實際勝率","偏離值"]:
                t1_html += f'<th{"" if col=="年齡層" else " class=c"}>{col}</th>'
            t1_html += "</tr></thead><tbody>"
            for i, row in t1.iterrows():
                bg  = "#fff" if i%2==0 else "#f3f6fd"
                dev = row["deviation"]
                dev_str = f"{dev*100:+.1f}%"
                dev_cls = "pos" if dev > 0.01 else ("neg" if dev < -0.01 else "")
                t1_html += (
                    f'<tr style="background:{bg}">'
                    f'<td>{row["age_bracket"]}</td>'
                    f'<td class="c">{row["count"]}</td>'
                    f'<td class="c">{row["pred"]*100:.1f}%</td>'
                    f'<td class="c"><strong>{row["actual"]*100:.1f}%</strong></td>'
                    f'<td class="c"><span class="{dev_cls}">{dev_str}</span></td>'
                    "</tr>"
                )
            t1_html += "</tbody></table></div>"
            st.html(t1_html)

            # ── 表二：年齡差分析 ──
            st.markdown("#### 表二：年齡差分析（次要）")
            st.caption(
                "按「台灣選手年齡 − 對手年齡」分組（需雙方都有出生年份）。"
                "正值代表台灣選手較年長。用途：驗證表一修正在實際對局中是否有效。"
            )
            if not diff_records:
                st.info("需要台灣選手和對手雙方都填入出生年份，才能計算年齡差。")
            else:
                df_dr = pd.DataFrame(diff_records)
                df_dr["bracket"] = df_dr["diff"].apply(diff_bracket)
                df_dr["bracket"] = pd.Categorical(df_dr["bracket"], categories=DIFF_BRACKETS, ordered=True)
                t2 = df_dr.groupby("bracket", observed=False).agg(
                    盤數=("tw_win","count"),
                    台灣實際勝率=("tw_win","mean"),
                    Elo預測勝率=("base_p","mean"),
                ).reset_index().rename(columns={"bracket":"年齡差（台灣－對手）"})
                t2 = t2[t2["盤數"] > 0]
                t2["偏離值"] = t2["台灣實際勝率"] - t2["Elo預測勝率"]

                t2_html = TABLE_CSS + '<div class="ptbl-wrap"><table class="ptbl"><thead><tr>'
                for col in ["年齡差（台灣－對手）","盤數","Elo 預測","實際勝率","偏離值"]:
                    t2_html += f'<th{"" if "年齡差" in col else " class=c"}>{col}</th>'
                t2_html += "</tr></thead><tbody>"
                for i, row in t2.iterrows():
                    bg  = "#fff" if i%2==0 else "#f3f6fd"
                    dev = row["偏離值"]
                    dev_str = f"{dev*100:+.1f}%"
                    dev_cls = "pos" if dev > 0.01 else ("neg" if dev < -0.01 else "")
                    t2_html += (
                        f'<tr style="background:{bg}">'
                        f'<td>{row["年齡差（台灣－對手）"]}</td>'
                        f'<td class="c">{row["盤數"]}</td>'
                        f'<td class="c">{row["Elo預測勝率"]*100:.1f}%</td>'
                        f'<td class="c"><strong>{row["台灣實際勝率"]*100:.1f}%</strong></td>'
                        f'<td class="c"><span class="{dev_cls}">{dev_str}</span></td>'
                        "</tr>"
                    )
                t2_html += "</tbody></table></div>"
                st.html(t2_html)

        # ── 近期明細（含觀察組；三方各自標對錯）──
        st.markdown("### 近期對局明細（最近 20 筆）")
        recent = sorted(completed_all, key=lambda x: (str(x["date"]), str(x.get("start_time", ""))), reverse=True)[:20]
        def _mark(p, tw_won):
            if p is None or (isinstance(p, float) and math.isnan(p)):
                return "—"
            if abs(p - 50) < 1e-9:
                return f"{p:g}% ➖"
            return f"{p:g}% " + ("✅" if (p > 50) == tw_won else "❌")
        r_html = TABLE_CSS + '<div class="ptbl-wrap"><table class="ptbl"><thead><tr>'
        for col in ["日期","賽事","甲方","乙方","勝者","📐 Elo","🤖 Claude","🧚 Muse"]:
            r_html += f'<th{"" if col in ["日期","賽事","甲方","乙方"] else " class=c"}>{col}</th>'
        r_html += "</tr></thead><tbody>"
        for i,m in enumerate(recent):
            bg     = "#fff" if i%2==0 else "#f3f6fd"
            tw_won = m["actual_result"] == "台灣選手勝"
            obs    = m.get("category") == "觀察"
            nat    = f' ({m["opp_nationality"]})' if m.get("opp_nationality") and m.get("opp_nationality") != "台灣" else ""
            winner = m["taiwan_name"] if tw_won else m["opp_name"]
            badge  = (f'<span class="badge-win">{winner}</span>' if (tw_won and not obs)
                      else f'<span class="badge-lose">{winner}</span>' if not obs else f'<b>{winner}</b>')
            r_html += (f'<tr style="background:{bg}"><td>{str(m["date"])[:10]}</td><td>{m["event"]}{"（觀察）" if obs else ""}</td>'
                       f'<td>{m["taiwan_name"]}</td><td>{m["opp_name"]}{nat}</td><td class="c">{badge}</td>'
                       f'<td class="c">{_mark(m["system_win_prob"], tw_won)}</td>'
                       f'<td class="c">{_mark(claude_eff(m), tw_won)}</td>'
                       f'<td class="c">{_mark(m.get("muse_prob"), tw_won)}</td></tr>')
        r_html += "</tbody></table></div>"
        st.html(r_html)
        st.caption("勝率都是甲方贏的機率；✅＝看好的一方贏了，❌＝看錯，➖＝剛好五五波。綠色＝台灣選手贏、紅色＝對手贏，觀察組（兩邊都是外國選手）勝者用粗體。")

        st.markdown("---")
        export_cols = ["date","event","taiwan_name","taiwan_rating","opp_name","opp_nationality",
                       "opp_rating","opp_is_estimate","time_control","base_win_prob",
                       "system_win_prob","my_prediction","actual_result"]
        csv_bytes = df_c[export_cols].to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig")
        st.download_button("📥 匯出全部對局 CSV", data=csv_bytes,
                           file_name=f"match_predictions_{date.today()}.csv", mime="text/csv")

# ═══════════════════════════════════════════════════════════════════════════════
#  Tab 4：對手庫
# ═══════════════════════════════════════════════════════════════════════════════
with tab_opps:
    st.markdown("### 👥 對手庫管理")
    if not opponents:
        st.info("對手庫是空的，請在「新增對局」頁面建立第一位對手")
    else:
        for i, o in enumerate(opponents):
            by      = int(o.get("birth_year", 0))
            age_tag = f"（{date.today().year - by} 歲）" if by > 0 else "（年齡未填）"
            est_tag = "（估計值）" if o["is_estimate"] else ""
            with st.expander(f"{o['name']}　{o['nationality']}　{o['rating']}{est_tag}　{age_tag}"):
                ec1, ec2, ec3, ec4 = st.columns([1,1,1,1])
                with ec1:
                    new_r = st.number_input("等級分", value=int(o["rating"]), step=10, key=f"or_{i}")
                with ec2:
                    nat_opts = ["中國","韓國","日本","台灣","其他"]
                    _nat = str(o.get("nationality") or "其他")
                    if _nat not in nat_opts:            # 北美、歐洲等少見國籍：照原值列出，不要當掉
                        nat_opts.append(_nat)
                    new_nat = st.selectbox("國籍", nat_opts, index=nat_opts.index(_nat), key=f"onat_{i}")
                with ec3:
                    _by = int(o.get("birth_year") or 1990)
                    new_by2 = st.number_input("出生年份", 1930, 2025,
                                              value=min(max(_by, 1930), 2025),
                                              step=1, key=f"oby_{i}")
                with ec4:
                    new_e = st.checkbox("估計值", value=o["is_estimate"], key=f"oe_{i}")
                if st.button("💾 更新", key=f"oupd_{i}"):
                    try:
                        update_opponent_row(o["id"], int(new_r), new_nat, new_e, int(new_by2))
                        st.success("✅ 已更新"); st.rerun()
                    except Exception as e:
                        st.error(f"更新失敗：{e}")
                if st.button("🗑 刪除此對手", key=f"odel_{i}"):
                    try:
                        delete_opponent_row(o["id"]); st.rerun()
                    except Exception as e:
                        st.error(f"刪除失敗：{e}")

# ═══════════════════════════════════════════════════════════════════════════════
#  Tab 5：設定
# ═══════════════════════════════════════════════════════════════════════════════
with tab_cfg:
    st.markdown("### ⚙️ 可調參數")
    st.caption("對手等級分為估計值時，系統將勝率向 50% 壓縮。1.0=不壓縮；0.5=折半壓縮。")
    s1, s2 = st.columns(2)
    with s1:
        c1_val = st.slider("單方估計值壓縮係數", 0.50, 1.00,
                           float(settings.get("compression_one", 0.85)), 0.05,
                           help="對手是估計值時。預設 0.85")
    with s2:
        c2_val = st.slider("雙方估計值壓縮係數", 0.50, 1.00,
                           float(settings.get("compression_both", 0.75)), 0.05,
                           help="雙方都是估計值時。預設 0.75")
    st.markdown("#### 預覽（基準勝率 70%）")
    ex1 = round(50 + (70-50)*c1_val, 1)
    ex2 = round(50 + (70-50)*c2_val, 1)
    pc1, pc2, pc3 = st.columns(3)
    pc1.metric("原始 Elo", "70.0%")
    pc2.metric(f"單方估計（×{c1_val:.2f}）", f"{ex1}%", f"−{70-ex1:.1f}%")
    pc3.metric(f"雙方估計（×{c2_val:.2f}）", f"{ex2}%", f"−{70-ex2:.1f}%")
    st.markdown("<br>", unsafe_allow_html=True)
    if st.button("💾 儲存設定", type="primary", key="btn_save_cfg"):
        try:
            save_settings(c1_val, c2_val)
            st.success("✅ 設定已儲存至 Google Sheets")
        except Exception as e:
            st.error(f"儲存失敗：{e}")
