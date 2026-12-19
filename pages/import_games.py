"""
正式賽匯入 — 上傳「海峰棋院成績查詢」下載的 Excel，挑出我方對局，一鍵入帳
"""

import io
from datetime import date

import streamlit as st
import pandas as pd

import elo_core as core
import goratings as gr
import import_core as imp
from sheets_io import load_players, load_history_raw, add_players, settle_matches, autofill_predictions

st.set_page_config(page_title="正式賽匯入", page_icon="📥", layout="wide",
                   initial_sidebar_state="collapsed")
st.markdown("""
<style>
.main .block-container{max-width:1300px!important;padding:2rem 3rem!important;}
h1{font-size:2.2rem!important;font-weight:900!important;}
.stButton>button{height:56px!important;font-size:1.1rem!important;font-weight:800!important;border-radius:12px!important;}
</style>
""", unsafe_allow_html=True)

st.title("📥 正式賽匯入")
st.markdown(
    "**每週一的步驟**：① 打開成績查詢 → 「比賽資料」→ **下載全部比賽（年份-賽名）**　"
    "② 把下載的 Excel 拖進下面　③ 看一眼清單，按「結算」。"
)
st.caption("要下載「全部」比賽：新對手的起始分是用 10 年的對局回推的，只給部分比賽會推不準。")

if "imp_result" in st.session_state:
    ok, msgs = st.session_state.pop("imp_result")
    (st.success if ok else st.error)(msgs[0])
    for m in msgs[1:]:
        st.markdown(f"- {m}")

up = st.file_uploader("成績查詢下載的 Excel", type=["xlsx", "xls"], key="imp_file")
cutoff = st.date_input("只匯入這天以後的對局", value=imp.DEFAULT_CUTOFF, key="imp_cutoff",
                       help="這天以前的正式賽你已經手動輸入過，不再匯入，避免重複計分")

if up is None:
    st.stop()


@st.cache_data(show_spinner="讀取 Excel…")
def parse(data: bytes) -> pd.DataFrame:
    return imp.parse_export(io.BytesIO(data))


try:
    games = parse(up.getvalue())
except Exception as e:
    st.error(f"讀不懂這個檔案：{e}")
    st.stop()

df_players = load_players()
players = df_players.to_dict("records")
hist_rows = load_history_raw()
cands, new_opps, (a, b, pts) = imp.build_candidates(games, players, hist_rows, cutoff)

st.caption(
    f"檔案共 {len(games):,} 盤（{games['date'].min()} ～ {games['date'].max()}）。"
    f"分數換算：我方 ≈ {a:.0f} + {b:.3f} × 資料庫分數（用 {len(pts)} 位兩邊都有的選手）"
)

if not cands:
    st.info(f"{cutoff} 以後沒有我方選手的對局。")
    st.stop()

n_new = sum(c["status"] == "新" for c in cands)
n_done = sum(c["status"] == "已匯入" for c in cands)
n_sus = sum(c["status"] in ("疑似已手動輸入", "請確認（可能已用代號輸入）") for c in cands)
m1, m2, m3, m4 = st.columns(4)
m1.metric("我方對局", len(cands))
m2.metric("待匯入", n_new)
m3.metric("已匯入過", n_done)
m4.metric("疑似已手動輸入", n_sus)
if n_sus:
    st.caption("「疑似已手動輸入」預設不勾（勝負組合或代號備註真名對得上）；"
               "「請確認」預設勾選（同隊員近期有一盤備註空白的代號紀錄，可能是同一盤），請看一眼再決定。")

# ── 名單裡沒有的人 ──────────────────────────────────────────────
@st.cache_data(ttl=6 * 3600, show_spinner="讀取 goratings 排名…")
def _gr_list():
    for f in (gr.fetch_all, gr.fetch_vks):
        try:
            return f()
        except Exception:
            continue
    return []


GR = _gr_list()
GR_OFF, _gr_pairs = gr.team_offset(GR, players) if GR else (0, [])


def gr_match(name):
    """外國選手：goratings 名字唯一對上才算（繁簡、空格都正規化）"""
    k = gr.norm(name)
    hits = [g for g in GR if gr.norm(g["name_zh"]) == k]
    return hits[0] if len(hits) == 1 else None


anchors = [p for p in players if p.get("類型") == core.TYPE_ANCHOR]
anchor_labels = [""] + [f"{int(p['號碼']):02d} - {p['姓名']} ({int(p['等級分'])})" for p in
                        sorted(anchors, key=lambda p: -int(p["等級分"]))]
pending_names = {n for c in cands if c["status"] != "已匯入" for n in c["missing"]}
opp_choice = {}
if pending_names:
    st.markdown("### 👤 名單裡沒有的對手")
    st.caption(
        f"國內選手預設「新增為對手」，起始分由資料庫回推。外國選手預設「外籍固定分」：用本名加入名單，"
        f"分數＝goratings 本人分數＋{GR_OFF}（我們和 goratings 的差距，{len(_gr_pairs)} 位台灣選手的中位數），"
        "之後固定不動，只有我們隊員加減分。goratings 找不到的人預設略過，請告訴 Claude 是誰。"
    )
    rows = []
    for n in sorted(pending_names, key=lambda x: -new_opps[x]["資料庫盤數"]):
        info = new_opps[n]
        domestic = info["國內"] and info["建議分數"] is not None
        g = None if domestic else gr_match(n)
        rows.append({
            "姓名": n,
            "資料庫盤數": info["資料庫盤數"],
            "處理方式": "新增為對手" if domestic else ("外籍固定分" if g else "略過"),
            "起始分": (info["建議分數"] if domestic else (int(g["rating"]) + GR_OFF if g else 3000)),
            "goratings": f"{gr.CC_NAME.get(g['cc'], '')} {g['rating']}" if g else "",
            "對應代號": "",
        })
    opp_df = st.data_editor(
        pd.DataFrame(rows), hide_index=True, use_container_width=True, key="imp_opps",
        disabled=["姓名", "資料庫盤數", "goratings"],
        column_config={
            "處理方式": st.column_config.SelectboxColumn(
                options=["新增為對手", "外籍固定分", "對應到代號", "略過"], required=True),
            "起始分": st.column_config.NumberColumn(step=10, help="新增為對手時使用"),
            "對應代號": st.column_config.SelectboxColumn(options=anchor_labels,
                                                    help="處理方式選「對應到代號」時使用"),
        },
    )
    opp_choice = {r["姓名"]: r for r in opp_df.to_dict("records")}


def resolvable(c) -> bool:
    for n in c["missing"]:
        ch = opp_choice.get(n, {})
        if ch.get("處理方式") in ("新增為對手", "外籍固定分"):
            continue
        if ch.get("處理方式") == "對應到代號" and ch.get("對應代號"):
            continue
        return False
    return True


# ── 對局清單 ────────────────────────────────────────────────────
st.markdown("### 📋 對局清單")
show_done = st.toggle("顯示已匯入過的對局", value=False, key="imp_show_done")
view = [c for c in cands if show_done or c["status"] != "已匯入"]
game_df = pd.DataFrame([{
    "匯入": c["status"] in ("新", "請確認（可能已用代號輸入）") and resolvable(c),
    "日期": c["date"].isoformat(),
    "賽事": f"{c['ev']} {c['st']}",
    "類別": f"{c['c1']}/{c['c2']}",
    "勝": c["winner"],
    "負": c["loser"],
    "狀態": c["status"] if resolvable(c) or c["status"] == "已匯入" else "缺對手（見上表）",
    "_key": c["key"],
} for c in view])
if game_df.empty:
    st.success("✅ 這段期間的對局都已經匯入過了")
    st.stop()

edited = st.data_editor(
    game_df, hide_index=True, use_container_width=True, key="imp_games",
    disabled=["日期", "賽事", "類別", "勝", "負", "狀態", "_key"],
    column_config={"_key": None, "匯入": st.column_config.CheckboxColumn(width="small")},
)
picked_keys = set(edited.loc[edited["匯入"], "_key"])
picked = [c for c in cands if c["key"] in picked_keys and c["status"] != "已匯入"]
blocked = [c for c in picked if not resolvable(c)]

st.markdown(f"已勾選 **{len(picked)}** 盤" + (f"，其中 {len(blocked)} 盤缺對手會被略過" if blocked else ""))

if st.button("⚡ 結算勾選的對局", type="primary", use_container_width=True, disabled=not picked):
    todo = [c for c in picked if resolvable(c)]
    with st.spinner("新增對手…"):
        basis_ver = f"{date.today().isoformat()} 我方≈{a:.0f}+{b:.3f}×資料庫（n={len(pts)}）"
        to_add = [{"姓名": n, "等級分": int(ch["起始分"]), "類型": core.TYPE_OPP, "隊別": "",
                   "定分依據": (f"資料庫{new_opps[n]['資料庫盤數']}盤 回推 {new_opps[n]['建議分數']}｜{basis_ver}"
                                + ("" if int(ch["起始分"]) == new_opps[n]["建議分數"] else f"｜教練改為 {int(ch['起始分'])}"))}
                  for n, ch in opp_choice.items()
                  if ch["處理方式"] == "新增為對手" and any(n in c["missing"] for c in todo)]
        to_add += [{"姓名": n, "等級分": int(ch["起始分"]), "類型": core.TYPE_ANCHOR, "隊別": "",
                    "定分依據": f"外籍固定分：goratings {ch.get('goratings', '')}＋校正 {GR_OFF}（{date.today().isoformat()}）"
                                + ("" if not ch.get("goratings") or int(ch["起始分"]) == int(str(ch["goratings"]).split()[-1]) + GR_OFF
                                   else f"｜改為 {int(ch['起始分'])}")}
                   for n, ch in opp_choice.items()
                   if ch["處理方式"] == "外籍固定分" and any(n in c["missing"] for c in todo)]
        name_to_num = add_players(to_add)
    for n, ch in opp_choice.items():
        if ch["處理方式"] == "對應到代號" and ch.get("對應代號"):
            name_to_num[n] = int(ch["對應代號"].split(" - ")[0])

    pairs, weeks, types, notes, keys = [], [], [], [], []
    for c in todo:
        pairs.append((name_to_num[c["winner"]], name_to_num[c["loser"]]))
        weeks.append(c["week"].isoformat())
        types.append(imp.history_type(c["c2"]))
        real = [n for n in c["missing"] if opp_choice.get(n, {}).get("處理方式") == "對應到代號"]
        notes.append(f"{c['ev']} {c['st']}" + (f"｜對手：{'、'.join(real)}" if real else ""))
        keys.append(c["key"])
    with st.spinner(f"結算 {len(pairs)} 盤…"):
        ok, msgs = settle_matches(pairs, weeks, types, notes, keys)
    head = (f"✅ 已匯入 {len(pairs)} 盤正式賽" + (f"，新增 {len(to_add)} 位對手" if to_add else "")) if ok \
        else "⚠️ 匯入失敗，沒有寫入任何對局"
    if ok:
        try:
            filled, review = autofill_predictions(
                [{"date": c["date"], "winner": c["winner"], "loser": c["loser"],
                  "winner_num": name_to_num.get(c["winner"]), "loser_num": name_to_num.get(c["loser"])} for c in todo])
            if filled:
                msgs = msgs + [f"🎯 預測自動對答案：{x}" for x in filled]
            if review:
                msgs = msgs + [f"⚠️ {x}" for x in review]
        except Exception as e:
            msgs = msgs + [f"⚠️ 預測自動對答案失敗（不影響等級分）：{e}"]
    st.session_state["imp_result"] = (ok, [head] + msgs)
    st.session_state.pop("imp_games", None)
    st.session_state.pop("imp_opps", None)
    st.rerun()
