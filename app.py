"""
圍棋隊伍等級分系統 — Desktop Dashboard
技術架構：Streamlit + Google Sheets (gspread)
本機：credentials.json / 雲端：st.secrets["gcp_service_account"]
"""

import os
import time
from datetime import datetime, timedelta
import streamlit as st
import gspread
from gspread.exceptions import APIError
from google.oauth2.service_account import Credentials
import pandas as pd
from gspread.utils import rowcol_to_a1

import elo_core as core

# ─── 頁面設定（wide 模式釋放橫向空間）───────────────────────────────────────
st.set_page_config(
    page_title="圍棋等級分系統",
    page_icon="⚫",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# ─── Dashboard CSS ───────────────────────────────────────────────────────────
st.markdown("""
<style>
/* ══ 主容器：最寬 1300px，左右留白 ══ */
.main .block-container {
    max-width: 1300px !important;
    padding: 2.5rem 3rem 3rem !important;
    margin: 0 auto !important;
}

/* ══ 標題 ══ */
h1 { font-size: 2.6rem !important; font-weight: 900 !important; letter-spacing: -0.5px; margin-bottom: 0.3rem !important; }
h3 { font-size: 1.45rem !important; font-weight: 800 !important; margin-bottom: 1.1rem !important; }

/* ══ 分隔線 ══ */
hr { border-color: #e5e7eb !important; margin: 2rem 0 !important; }

/* ══ 面板卡片（HTML class） ══ */
.panel {
    background: #f8f9fb;
    border: 1.5px solid #e4e6ea;
    border-radius: 18px;
    padding: 28px 28px 20px;
    margin-bottom: 8px;
}
.panel-title {
    font-size: 1.4rem;
    font-weight: 800;
    color: #111;
    margin-bottom: 20px;
}

/* ══ 下拉選單：26px 字體、高度 72px ══ */
div[data-baseweb="select"] > div:first-child {
    min-height: 72px !important;
    border-radius: 12px !important;
    padding: 0 20px !important;
    font-size: 24px !important;
    display: flex !important;
    align-items: center !important;
    cursor: pointer !important;
    border: 2px solid #d0d0d0 !important;
    background: #fff !important;
    transition: border-color 0.15s, box-shadow 0.15s !important;
}
div[data-baseweb="select"] > div:first-child:hover {
    border-color: #555 !important;
    box-shadow: 0 0 0 3px rgba(0,0,0,0.06) !important;
}
div[data-baseweb="select"] span,
div[data-baseweb="select"] div[class*="singleValue"],
div[data-baseweb="select"] div[class*="ValueContainer"] {
    font-size: 24px !important;
    line-height: 1.3 !important;
}
div[data-baseweb="select"] div[class*="placeholder"] {
    font-size: 22px !important;
    color: #bbb !important;
}
/* 下拉清單選項 */
ul[data-baseweb="menu"] li {
    min-height: 62px !important;
    font-size: 22px !important;
    padding: 0 22px !important;
    display: flex !important;
    align-items: center !important;
}
/* 選單 label */
.stSelectbox > label {
    font-size: 1.15rem !important;
    font-weight: 700 !important;
    color: #333 !important;
    margin-bottom: 6px !important;
}

/* ══ 按鈕：大氣感 ══ */
.stButton > button {
    height: 72px !important;
    font-size: 1.35rem !important;
    font-weight: 800 !important;
    border-radius: 12px !important;
    width: 100% !important;
    letter-spacing: 0.04em !important;
    transition: opacity 0.15s, transform 0.1s, box-shadow 0.15s !important;
}
.stButton > button:hover { box-shadow: 0 4px 16px rgba(0,0,0,0.13) !important; }
.stButton > button:active { transform: scale(0.97) !important; }

/* ══ Tabs ══ */
.stTabs [data-baseweb="tab"] {
    font-size: 1.2rem !important;
    font-weight: 700 !important;
    padding: 12px 28px !important;
}

/* ══ Alert 訊息 ══ */
div[data-testid="stAlert"] {
    border-radius: 12px !important;
    font-size: 1.1rem !important;
    padding: 14px 20px !important;
}

/* ══ Caption ══ */
.stCaption { font-size: 1rem !important; }

/* ══ Progress bar ══ */
.stProgress > div > div { border-radius: 8px !important; }

/* ══ Spinner ══ */
.stSpinner > div { font-size: 1.1rem !important; }

/* ══ 選手名單 HTML 表格 ══ */
.elo-table-wrap {
    max-width: 820px;
    margin: 0 auto;
    border-radius: 16px;
    overflow: hidden;
    box-shadow: 0 4px 24px rgba(0,0,0,0.10);
}
.elo-table {
    width: 100%;
    border-collapse: collapse;
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Noto Sans TC', sans-serif;
}
.elo-table thead tr {
    background: #1e293b;
    color: #f1f5f9;
}
.elo-table th {
    padding: 18px 22px;
    font-size: 20px;
    font-weight: 800;
    letter-spacing: 0.04em;
    border: none;
}
.elo-table td {
    padding: 17px 22px;
    font-size: 24px;
    border-bottom: 1px solid #e8ecf0;
}
.elo-table tbody tr:nth-child(odd)  td { background: #ffffff; }
.elo-table tbody tr:nth-child(even) td { background: #f3f6fd; }
.elo-table tbody tr:hover td {
    background: #dbeafe !important;
    transition: background 0.12s ease;
}
.elo-col-num  { text-align: center; width: 18%; }
.elo-col-name { text-align: left;   width: 52%; font-weight: 500; }
.elo-col-elo  { text-align: center; width: 30%; font-weight: 700; color: #1d4ed8; }
.elo-col-rank { text-align: center; width: 10%; color: #64748b; font-weight: 600; }
</style>
""", unsafe_allow_html=True)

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
                   "輸入時間", "對局週", "類型", "備註"]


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
def settle_matches(pairs: list, week: str, game_type: str, notes: list = None):
    """
    pairs: [(勝者號碼, 敗者號碼), ...] 依序結算。
    整批只讀 1 次選手表、寫 1 次 History、寫 1 次等級分欄，不再逐盤呼叫 API。
    """
    notes = notes or [""] * len(pairs)
    ss = open_spreadsheet()
    players_ws = ss.worksheet(SHEET_PLAYERS)
    history_ws = ss.worksheet(SHEET_HISTORY)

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

    # 寫 History（一次）
    ensure_headers(history_ws, HISTORY_HEADERS[6:])
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    rows = [[r["w"], r["w_name"], r["old_w"], r["l"], r["l_name"], r["old_l"], ts, week, game_type, note]
            for r, note in zip(results, notes)]
    api_call_with_retry(history_ws.append_rows, rows, value_input_option="USER_ENTERED")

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


# ─── 選手表初始化（補「類型」「隊別」欄）────────────────────────────────────
def apply_init(rows: list):
    """rows: [{"號碼","姓名","類型","隊別","建議等級分"}]，依號碼寫回"""
    ws = open_spreadsheet().worksheet(SHEET_PLAYERS)
    cols = ensure_headers(ws, ["號碼", "姓名", "等級分"] + PLAYER_EXTRA_COLS)
    records = api_call_with_retry(ws.get_all_records)
    by_num = {int(r["號碼"]): r for r in rows}
    n = len(records)
    for field, key in [("類型", "類型"), ("隊別", "隊別"), ("等級分", "建議等級分")]:
        c = cols[field]
        vals = [[by_num.get(int(r["號碼"]), {}).get(key, r.get(field, ""))] for r in records]
        api_call_with_retry(ws.update, values=vals,
                            range_name=f"{rowcol_to_a1(2, c)}:{rowcol_to_a1(n + 1, c)}")


# ─── 復原 ────────────────────────────────────────────────────────────────────
def undo_last():
    ss = open_spreadsheet()
    players_ws = ss.worksheet(SHEET_PLAYERS)
    history_ws = ss.worksheet(SHEET_HISTORY)

    all_vals = api_call_with_retry(history_ws.get_all_values)
    if len(all_vals) < 2:
        return False, "沒有可以復原的紀錄"

    last = all_vals[-1]
    try:
        w_num, w_name, old_r_w = int(last[0]), last[1], int(last[2])
        l_num, l_name, old_r_l = int(last[3]), last[4], int(last[5])
    except (IndexError, ValueError):
        return False, "History 資料格式有誤"

    records = api_call_with_retry(players_ws.get_all_records)
    df = pd.DataFrame(records)
    df["號碼"] = df["號碼"].astype(int)

    w_rows = df[df["號碼"] == w_num]
    l_rows = df[df["號碼"] == l_num]
    if w_rows.empty or l_rows.empty:
        return False, "找不到選手資料"

    api_call_with_retry(players_ws.update_cell, w_rows.index[0] + 2, 3, old_r_w)
    api_call_with_retry(players_ws.update_cell, l_rows.index[0] + 2, 3, old_r_l)
    api_call_with_retry(history_ws.delete_rows, len(all_vals))

    return True, f"↩️ 已復原：**{w_name}** → {old_r_w}　｜　**{l_name}** → {old_r_l}"


# ─── 歷史資料與近況分析 ──────────────────────────────────────────────────────
def load_history() -> pd.DataFrame:
    ws = open_spreadsheet().worksheet(SHEET_HISTORY)
    all_vals = api_call_with_retry(ws.get_all_values)
    if len(all_vals) < 2:
        return pd.DataFrame()
    rows = []
    for row in all_vals[1:]:
        if len(row) >= 6 and row[0]:
            try:
                rows.append({
                    "勝者號碼": int(row[0]),
                    "勝者姓名": row[1],
                    "勝者舊分": int(row[2]),
                    "敗者號碼": int(row[3]),
                    "敗者姓名": row[4],
                    "敗者舊分": int(row[5]),
                    "時間": row[6] if len(row) > 6 and row[6] else "—",
                })
            except (ValueError, IndexError):
                continue
    return pd.DataFrame(rows)


def get_player_matches(player_num: int, df_hist: pd.DataFrame) -> pd.DataFrame:
    """取得某選手所有對局，並計算分數變化"""
    records = []
    for _, row in df_hist.iterrows():
        if row["勝者號碼"] == player_num:
            r_self, r_opp = row["勝者舊分"], row["敗者舊分"]
            opp_name, result = row["敗者姓名"], "勝"
        elif row["敗者號碼"] == player_num:
            r_self, r_opp = row["敗者舊分"], row["勝者舊分"]
            opp_name, result = row["勝者姓名"], "敗"
        else:
            continue
        e_w = 1 / (1 + 10 ** ((r_opp - r_self) / 400))
        delta = round(16 * (1 - e_w))
        change = delta if result == "勝" else -delta
        records.append({
            "時間": row["時間"],
            "結果": result,
            "對手": opp_name,
            "對手當時分": r_opp,
            "分數變化": change,
        })
    return pd.DataFrame(records)


def check_circuit_breaker(matches: pd.DataFrame):
    """檢查三個熔斷指標，回傳警報列表"""
    alerts = []
    if matches.empty:
        return alerts

    # 指標1：單場爆冷失分 > 25
    worst = matches["分數變化"].min()
    if worst <= -25:
        alerts.append(("🔴", "爆冷熔斷", f"曾單場失分 {worst} 分（閾值 −25）"))

    # 指標2：近7天累計失分 > 40（有時間戳才算）
    timed = matches[matches["時間"] != "—"].copy()
    if not timed.empty:
        cutoff = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
        recent7 = timed[timed["時間"] >= cutoff]
        net7 = recent7["分數變化"].sum()
        if net7 <= -40:
            alerts.append(("🔴", "週度失血", f"近 7 天累計失分 {net7} 分（閾值 −40）"))
        elif net7 <= -20:
            alerts.append(("🟡", "週度預警", f"近 7 天累計失分 {net7} 分"))

    # 指標3：目前連敗數
    streak = 0
    for r in reversed(matches["結果"].tolist()):
        if r == "敗":
            streak += 1
        else:
            break
    if streak >= 3:
        alerts.append(("🔴", "連敗熔斷", f"目前 {streak} 連敗"))
    elif streak == 2:
        alerts.append(("🟡", "連敗預警", f"目前 {streak} 連敗，需留意心態"))

    return alerts


# ════════════════════════════════════════════════════════════════════════════
#  主介面
# ════════════════════════════════════════════════════════════════════════════
st.title("⚫⚪ 圍棋隊伍等級分系統")
st.caption("戰情儀表板　｜　Elo K=16")

# 載入選手
df_all = load_players()
initialized = players_initialized(df_all)
ordered = core.option_order(df_all.to_dict("records"))
player_opts = [core.option_label(p) for p in ordered]
TYPE_BY_NUM = {int(p["號碼"]): (p.get("類型") or "") for p in ordered}

winner_opts = [None] + player_opts
loser_opts  = [None] + player_opts

def fmt_w(x): return "── 請選擇勝者 ──" if x is None else x
def fmt_l(x): return "── 請選擇敗者 ──" if x is None else x
def parse_num(opt: str) -> int: return int(opt.split(" - ")[0])
def is_anchor(opt) -> bool: return opt is not None and TYPE_BY_NUM.get(parse_num(opt)) == core.TYPE_ANCHOR


def show_results(ok, msgs):
    if ok:
        st.success(f"✅ 完成 {len(msgs)} 筆")
        for m in msgs:
            st.markdown(f"- {m}")
    else:
        for m in msgs:
            st.error(f"⚠️ {m}")


# ── 結算結果在 rerun 後仍顯示 ──
if "last_result" in st.session_state:
    show_results(*st.session_state.pop("last_result"))

if not initialized:
    st.warning("⚙️ 選手表還沒有「類型」欄，代號選手目前仍會浮動。請到頁面最下方「系統設定」完成初始化。")

# ── 這批對局的共同資訊 ──
mc1, mc2, mc3 = st.columns([1, 1, 2])
with mc1:
    week_sel = st.date_input("📅 對局週（填該週週一）", value=core.last_monday(), key="week_sel")
with mc2:
    gtype_sel = st.selectbox("🏷 類型", core.GAME_TYPES, index=0, key="gtype_sel")
with mc3:
    st.markdown("<br>", unsafe_allow_html=True)
    st.caption("💡 選單點開後直接打字就能搜尋（例：打「林君」）。隊員排最前面，⚓ 是固定分數的代號。")
WEEK_STR = week_sel.isoformat()


# ══════════════════════════════════════════════════════════════
#  上半部：左右並排（單筆 ｜ 批次）
# ══════════════════════════════════════════════════════════════
col_left, col_right = st.columns([1, 1], gap="large")

# ── 左側：單筆結算 ─────────────────────────────────────────
with col_left:
    st.markdown('<div class="panel">', unsafe_allow_html=True)
    st.markdown("### 📝 單筆結算")

    c1, c2 = st.columns(2)
    with c1:
        winner_sel = st.selectbox(
            "🏆 勝者", winner_opts, format_func=fmt_w, index=0, key="single_winner"
        )
    with c2:
        loser_sel = st.selectbox(
            "❌ 敗者", loser_opts, format_func=fmt_l, index=0, key="single_loser"
        )
    single_note = ""
    if is_anchor(winner_sel) or is_anchor(loser_sel):
        single_note = st.text_input("對手真名（選填）", key="single_note",
                                    placeholder="例：李軒豪。不填也可以")

    st.markdown("<br>", unsafe_allow_html=True)
    settle = st.button("⚡ 結算", type="primary", use_container_width=True, key="btn_settle")

    st.markdown("<br>", unsafe_allow_html=True)
    col_u, col_sp = st.columns([1, 2])
    with col_u:
        undo = st.button("↩️ 復原上一步", use_container_width=True, key="btn_undo")

    st.markdown('</div>', unsafe_allow_html=True)

    # 防呆驗證
    if settle:
        if winner_sel is None and loser_sel is None:
            st.error("⚠️ 請選擇勝者與敗者")
        elif winner_sel is None:
            st.error("⚠️ 請選擇勝者")
        elif loser_sel is None:
            st.error("⚠️ 請選擇敗者")
        elif winner_sel == loser_sel:
            st.error("⚠️ 勝者與敗者不能是同一人！")
        else:
            with st.spinner("更新中…"):
                ok, msgs = settle_matches([(parse_num(winner_sel), parse_num(loser_sel))],
                                          WEEK_STR, gtype_sel, [single_note.strip()])
            st.session_state["last_result"] = (ok, msgs)
            if ok:
                for k in ["single_winner", "single_loser", "single_note"]:
                    st.session_state.pop(k, None)
            st.rerun()

    if undo:
        with st.spinner("復原中…"):
            ok, msg = undo_last()
        (st.success if ok else st.warning)(msg)
        if ok:
            st.rerun()


# ── 右側：批次輸入 ─────────────────────────────────────────
with col_right:
    st.markdown('<div class="panel">', unsafe_allow_html=True)
    st.markdown("### 📋 批次輸入")
    st.caption("空白行自動略過，依上到下順序結算。整批一次寫入，不用再等。")

    if "batch_rows" not in st.session_state:
        st.session_state.batch_rows = 6

    def clear_batch():
        for i in range(60):
            for p in ("bw_", "bl_", "bn_"):
                st.session_state.pop(f"{p}{i}", None)

    ca, cb = st.columns(2)
    with ca:
        if st.button("➕ 新增一行", use_container_width=True):
            st.session_state.batch_rows += 1
            st.rerun()
    with cb:
        if st.button("🗑 清除所有行", use_container_width=True):
            st.session_state.batch_rows = 6
            clear_batch()
            st.rerun()

    st.markdown("<br>", unsafe_allow_html=True)

    batch_rows = []
    for i in range(st.session_state.batch_rows):
        r1, r2 = st.columns(2)
        with r1:
            bw = st.selectbox(f"🏆 勝者 {i+1}", winner_opts, format_func=fmt_w, index=0, key=f"bw_{i}")
        with r2:
            bl = st.selectbox(f"❌ 敗者 {i+1}", loser_opts, format_func=fmt_l, index=0, key=f"bl_{i}")
        note = ""
        if is_anchor(bw) or is_anchor(bl):
            note = st.text_input(f"第 {i+1} 行 對手真名（選填）", key=f"bn_{i}")
        batch_rows.append((bw, bl, note))

    st.markdown("<br>", unsafe_allow_html=True)

    if st.button("⚡ 批次結算", type="primary", use_container_width=True):
        filled = [(i, w, l, n) for i, (w, l, n) in enumerate(batch_rows) if w is not None or l is not None]
        errs = []
        for i, w, l, _ in filled:
            if w is None:
                errs.append(f"第 {i+1} 行：未選擇勝者")
            elif l is None:
                errs.append(f"第 {i+1} 行：未選擇敗者")
            elif w == l:
                errs.append(f"第 {i+1} 行：勝敗同一人（{w}）")
        if not filled:
            st.warning("⚠️ 請至少填寫一行")
        elif errs:
            # 有任何一行不完整就整批不送，避免只結算一半
            st.error("⚠️ 以下幾行要先修正，整批都還沒結算：")
            for e in errs:
                st.markdown(f"- {e}")
        else:
            with st.spinner(f"結算 {len(filled)} 盤…"):
                ok, msgs = settle_matches(
                    [(parse_num(w), parse_num(l)) for _, w, l, _ in filled],
                    WEEK_STR, gtype_sel, [n.strip() for *_, n in filled],
                )
            st.session_state["last_result"] = (ok, msgs)
            if ok:
                clear_batch()
            st.rerun()

    st.markdown('</div>', unsafe_allow_html=True)


# ── 新增選手 ───────────────────────────────────────────────
with st.expander("➕ 新增選手（不用再開試算表）"):
    na1, na2, na3, na4 = st.columns([2, 1, 1, 1])
    with na1:
        np_name = st.text_input("姓名", key="np_name", placeholder="例：林立祥，或「三千七星中國」")
    with na2:
        np_rating = st.number_input("等級分", 1500, 4500, 3000, 10, key="np_rating")
    with na3:
        np_type = st.selectbox("類型", core.PLAYER_TYPES, index=1, key="np_type",
                               help="代號：分數固定不動的記錄標的")
    with na4:
        np_team = st.selectbox("隊別", ["", core.TEAM_ELITE, core.TEAM_NEW], key="np_team",
                               format_func=lambda x: x or "（無）")
    if st.button("💾 新增", key="btn_add_player"):
        nm = np_name.strip()
        if not nm:
            st.error("請填姓名")
        else:
            ok, msg = add_player(nm, int(np_rating), np_type, np_team)
            if ok:
                st.session_state["last_result"] = (True, [msg])
                st.session_state.pop("np_name", None)
                st.rerun()
            else:
                st.error(msg)
# ══════════════════════════════════════════════════════════════
#  下半部：選手名單（HTML 表格，置中 820px，斑馬紋 + Hover）
# ══════════════════════════════════════════════════════════════
st.markdown("<br>", unsafe_allow_html=True)
st.markdown("---")
st.markdown("### 📋 選手名單")


TABLE_CSS = """
<style>
.elo-table-wrap{max-width:820px;margin:0 auto;border-radius:16px;overflow:hidden;box-shadow:0 4px 24px rgba(0,0,0,.10);}
.elo-table{width:100%;border-collapse:collapse;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','Noto Sans TC',sans-serif;}
.elo-table thead tr{background:#1e293b;color:#f1f5f9;}
.elo-table th{padding:18px 22px;font-size:20px;font-weight:800;letter-spacing:.04em;border:none;white-space:nowrap;}
.elo-table td{padding:17px 22px;font-size:24px;border-bottom:1px solid #e8ecf0;}
.elo-table tbody tr:nth-child(odd) td{background:#ffffff;}
.elo-table tbody tr:nth-child(even) td{background:#f3f6fd;}
.elo-table tbody tr:hover td{background:#dbeafe!important;transition:background .12s ease;}
.elo-col-num{text-align:center;width:18%;}
.elo-col-name{text-align:left;width:52%;font-weight:500;}
.elo-col-elo{text-align:center;width:30%;font-weight:700;color:#1d4ed8;}
.elo-col-rank{text-align:center;width:10%;color:#64748b;font-weight:600;}
</style>
"""

def build_table(df: pd.DataFrame, show_rank: bool = False) -> str:
    rank_th = '<th class="elo-col-rank">排名</th>' if show_rank else ""
    header = (
        "<thead><tr>"
        + rank_th
        + '<th class="elo-col-num">號碼</th>'
        + '<th class="elo-col-name">姓名</th>'
        + '<th class="elo-col-elo">等級分</th>'
        + "</tr></thead>"
    )
    rows = ""
    for _, row in df.iterrows():
        rank_td = f'<td class="elo-col-rank">{int(row["排名"])}</td>' if show_rank else ""
        rows += (
            "<tr>"
            + rank_td
            + f'<td class="elo-col-num">{int(row["號碼"])}</td>'
            + f'<td class="elo-col-name">{row["姓名"]}</td>'
            + f'<td class="elo-col-elo">{int(row["等級分"])}</td>'
            + "</tr>"
        )
    return (
        TABLE_CSS
        + '<div class="elo-table-wrap">'
        + '<table class="elo-table">'
        + header
        + "<tbody>" + rows + "</tbody>"
        + "</table></div>"
    )


if df_all.empty:
    st.info("📭 尚無選手資料")
else:
    def team_df(team, legacy_nums):
        """有「隊別」欄就照欄位；整欄都空白時退回舊版號碼名單"""
        if (df_all["隊別"] != "").any():
            return df_all[df_all["隊別"] == team]
        return df_all[df_all["號碼"].isin(legacy_nums)]

    tab_num, tab_rank, tab_elite, tab_new, tab_stats = st.tabs(["🔢 號碼排序", "🏅 英雄榜排名", "🥇 菁英隊英雄榜", "🌟 新銳隊英雄榜", "📊 選手近況"])

    with tab_num:
        df_n = df_all.sort_values("號碼").reset_index(drop=True)
        st.html(build_table(df_n, show_rank=False))

    with tab_rank:
        df_r = df_all.sort_values("等級分", ascending=False).reset_index(drop=True)
        df_r.insert(0, "排名", range(1, len(df_r) + 1))
        st.html(build_table(df_r, show_rank=True))

    with tab_elite:
        df_elite = (
            team_df(core.TEAM_ELITE, core.LEGACY_ELITE)
            .sort_values("等級分", ascending=False)
            .reset_index(drop=True)
        )
        df_elite.insert(0, "排名", range(1, len(df_elite) + 1))
        st.caption("菁英隊：選手表「隊別」為菁英的選手，依等級分排名")
        st.html(build_table(df_elite, show_rank=True))

    with tab_new:
        df_new = (
            team_df(core.TEAM_NEW, core.LEGACY_NEW)
            .sort_values("等級分", ascending=False)
            .reset_index(drop=True)
        )
        df_new.insert(0, "排名", range(1, len(df_new) + 1))
        st.caption("新銳隊：選手表「隊別」為新銳的選手，依等級分排名")
        st.html(build_table(df_new, show_rank=True))

    with tab_stats:
        st.markdown("#### 📊 選手近況與熔斷分析")
        stats_sel = st.selectbox("選擇選手", player_opts, key="stats_player")

        if st.button("🔍 分析", key="btn_stats"):
            player_num  = parse_num(stats_sel)
            player_name = str(df_all.loc[df_all["號碼"] == player_num, "姓名"].iloc[0])

            with st.spinner("讀取對局紀錄…"):
                df_hist = load_history()

            if df_hist.empty:
                st.info("尚無對局紀錄")
            else:
                matches = get_player_matches(player_num, df_hist)
                if matches.empty:
                    st.info(f"{player_name} 尚無對局紀錄")
                else:
                    # ── 數據摘要 ──
                    total = len(matches)
                    wins  = (matches["結果"] == "勝").sum()
                    net   = matches["分數變化"].sum()

                    c1, c2, c3, c4 = st.columns(4)
                    c1.metric("總對局", total)
                    c2.metric("勝", wins)
                    c3.metric("敗", total - wins)
                    c4.metric("累計得失分", f"{'+' if net >= 0 else ''}{net}")

                    # ── 熔斷警報 ──
                    alerts = check_circuit_breaker(matches)
                    st.markdown("##### 熔斷指標")
                    if alerts:
                        for icon, title, detail in alerts:
                            if icon == "🔴":
                                st.error(f"{icon} **{title}**　{detail}")
                            else:
                                st.warning(f"{icon} **{title}**　{detail}")
                    else:
                        st.success("✅ 目前無熔斷警報，狀態正常")

                    # ── 近期對局明細（最新10筆） ──
                    st.markdown("##### 近期對局（最新 10 筆）")
                    recent = matches.tail(10).iloc[::-1].reset_index(drop=True)
                    rows_html = ""
                    for _, r in recent.iterrows():
                        color = "#16a34a" if r["結果"] == "勝" else "#dc2626"
                        sign  = "+" if r["分數變化"] > 0 else ""
                        rows_html += (
                            "<tr>"
                            f'<td style="text-align:center">{r["時間"]}</td>'
                            f'<td style="text-align:center;font-weight:700;color:{color}">{r["結果"]}</td>'
                            f'<td style="text-align:left">{r["對手"]}</td>'
                            f'<td style="text-align:center;color:#555">{r["對手當時分"]}</td>'
                            f'<td style="text-align:center;font-weight:700;color:{color}">{sign}{r["分數變化"]}</td>'
                            "</tr>"
                        )
                    st.html(
                        TABLE_CSS
                        + '<div class="elo-table-wrap"><table class="elo-table"><thead><tr>'
                        + '<th style="text-align:center;width:22%">時間</th>'
                        + '<th style="text-align:center;width:10%">勝敗</th>'
                        + '<th style="text-align:left;width:33%">對手</th>'
                        + '<th style="text-align:center;width:20%">對手當時分</th>'
                        + '<th style="text-align:center;width:15%">分數變化</th>'
                        + "</tr></thead><tbody>" + rows_html + "</tbody></table></div>"
                    )


# ══════════════════════════════════════════════════════════════
#  系統設定：選手表初始化（補「類型」「隊別」，代號校正回名義分數）
# ══════════════════════════════════════════════════════════════
st.markdown("---")
with st.expander("⚙️ 系統設定：選手類型初始化", expanded=not initialized):
    st.caption(
        "系統依目前名單自動建議每個人的類型。**代號**的分數會固定不動；"
        "名稱帶分數的代號（如「三千二星中國」）會校正回名義分數。"
        "下表可以直接改，確認後按「套用」才會寫入試算表。"
    )
    base = df_all.to_dict("records")
    sugg = pd.DataFrame(core.suggest_rows(base))
    if initialized:
        # 已初始化：以試算表現有值為準，只供檢視與修改
        cur = df_all.set_index("號碼")
        sugg["類型"] = sugg["號碼"].map(cur["類型"]).replace("", core.TYPE_OPP)
        sugg["隊別"] = sugg["號碼"].map(cur["隊別"])
        sugg["建議等級分"] = sugg["目前等級分"]
    edited = st.data_editor(
        sugg, hide_index=True, use_container_width=True, key="init_editor",
        disabled=["號碼", "姓名", "目前等級分"],
        column_config={
            "類型": st.column_config.SelectboxColumn(options=core.PLAYER_TYPES, required=True),
            "隊別": st.column_config.SelectboxColumn(options=["", core.TEAM_ELITE, core.TEAM_NEW]),
            "建議等級分": st.column_config.NumberColumn("寫入等級分", step=1),
        },
    )
    changed = edited[edited["建議等級分"] != edited["目前等級分"]]
    if len(changed):
        st.caption("會改分數的選手：" + "、".join(
            f"{r['姓名']} {r['目前等級分']}→{r['建議等級分']}" for _, r in changed.iterrows()))
    if st.button("✅ 套用到試算表", key="btn_apply_init"):
        with st.spinner("寫入中…"):
            apply_init(edited.to_dict("records"))
        st.session_state["last_result"] = (True, [f"已更新 {len(edited)} 位選手的類型與隊別"])
        st.rerun()
