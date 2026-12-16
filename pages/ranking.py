"""
排名賽 — 隊內循環賽的電子成績表：點選勝者、一鍵結算進等級分、總表自動產生
"""

from datetime import date

import streamlit as st
import pandas as pd

import elo_core as core
import ranking_core as rc
from sheets_io import load_players, load_ranking, save_event, history_keys, latest_week, settle_matches

st.set_page_config(page_title="排名賽", page_icon="🏆", layout="wide", initial_sidebar_state="collapsed")
st.markdown("""
<style>
.main .block-container{max-width:1300px!important;padding:2rem 3rem!important;}
h1{font-size:2.2rem!important;font-weight:900!important;}
.stButton>button{height:52px!important;font-size:1.05rem!important;font-weight:800!important;border-radius:12px!important;}
</style>
""", unsafe_allow_html=True)

st.title("🏆 排名賽")

if "rk_result" in st.session_state:
    ok, msgs = st.session_state.pop("rk_result")
    (st.success if ok else st.error)(msgs[0])
    for m in msgs[1:]:
        st.markdown(f"- {m}")

df_players = load_players()
players = df_players.to_dict("records")
names = {int(p["號碼"]): str(p["姓名"]) for p in players}
names.update(rc.POSITION_NAMES)
name_to_num = {v: k for k, v in names.items()}
all_rows = load_ranking()
hkeys = history_keys()

events = list(dict.fromkeys(str(r["賽事"]) for r in all_rows))

# ── 沒有任何賽事：提供載入第八次排名賽 ──────────────────────────
if not events:
    st.info("還沒有排名賽資料。")
    missing = [n for n in rc.SEED_ROSTER.values() if n not in name_to_num]
    if missing:
        st.warning("選手表裡找不到：" + "、".join(missing) + "，無法載入第八次排名賽。")
    elif st.button("📥 載入「新銳隊第八次排名賽」（照片辨識結果，Muse 已核對）", type="primary"):
        save_event(rc.SEED_NAME, rc.seed_event(name_to_num))
        st.session_state["rk_result"] = (True, ["已載入第八次排名賽：第一、四、五、七場標為已手動輸入，"
                                                "第六、八、九場有 9 盤待結算"])
        st.rerun()

# ── 照片辨識好的賽事：還沒載入就給一個按鈕 ─────────────────────────
if events and rc.ELITE3_NAME not in events:
    miss = [v for v in rc.ELITE3_ROSTER.values() if isinstance(v, str) and v not in name_to_num]
    if not miss and st.button("📥 載入「精英隊第三次排名賽」（照片辨識結果，有結果的都已輸入）", key="rk_seed_elite3"):
        save_event(rc.ELITE3_NAME, rc.seed_elite3(name_to_num))
        st.session_state["rk_event"] = rc.ELITE3_NAME
        st.session_state["rk_result"] = (True, ["已載入精英隊第三次排名賽（只給你看總表，有結果的盤都標為已輸入）"])
        st.rerun()

# ── 建立新排名賽 ────────────────────────────────────────────────
with st.expander("➕ 建立新排名賽", expanded=not events):
    ordered = core.option_order(players)
    opts = [None] + [f"{int(p['號碼']):02d} - {p['姓名']}" for p in ordered if p.get("類型") != core.TYPE_ANCHOR]
    nc1, nc2 = st.columns([3, 1])
    with nc1:
        new_name = st.text_input("賽事名稱", key="rk_new_name", placeholder="例：2027 新銳隊第一次排名賽")
    with nc2:
        n_slots = st.number_input("人數", 4, 16, 9, 1, key="rk_n")
    st.caption("9 或 10 人會用紙本成績表的對戰順序（9 人時 10 號輪空）；其他人數用標準循環賽排法。")
    picks = {}
    cols = st.columns(3)
    for s in range(1, int(n_slots) + 1):
        with cols[(s - 1) % 3]:
            picks[s] = st.selectbox(f"{s} 號籤", opts, key=f"rk_slot_{s}",
                                    format_func=lambda x: "── 選擇選手 ──" if x is None else x)
    if st.button("✅ 建立", key="rk_create"):
        chosen = [v for v in picks.values() if v]
        if not new_name.strip():
            st.error("請填賽事名稱")
        elif new_name.strip() in events:
            st.error("已經有同名的賽事")
        elif len(chosen) != int(n_slots):
            st.error(f"還有 {int(n_slots) - len(chosen)} 個籤號沒選人")
        elif len(set(chosen)) != len(chosen):
            st.error("同一位選手被選了兩次")
        else:
            roster = {s: int(v.split(" - ")[0]) for s, v in picks.items()}
            save_event(new_name.strip(), rc.build_event(new_name.strip(), roster))
            for s in range(1, 17):
                st.session_state.pop(f"rk_slot_{s}", None)
            st.session_state["rk_event"] = new_name.strip()
            st.session_state["rk_result"] = (True, [f"已建立「{new_name.strip()}」"])
            st.rerun()

if not events:
    st.stop()

# ── 選賽事 ──────────────────────────────────────────────────────
if st.session_state.get("rk_event") not in events:
    st.session_state["rk_event"] = events[-1]
ev = st.selectbox("賽事", list(reversed(events)), key="rk_event")
games = [r for r in all_rows if str(r["賽事"]) == ev]
for g in games:
    for c in ("場次", "甲籤", "乙籤", "甲號碼", "乙號碼"):
        g[c] = int(g[c] or 0)
    g["日期"] = str(g.get("日期", "")).strip()

st_count = {}
for g in games:
    s = rc.status(g, hkeys)
    st_count[s] = st_count.get(s, 0) + 1
real = len(games) - st_count.get("輪空", 0)
m1, m2, m3, m4 = st.columns(4)
m1.metric("已下", f"{real - st_count.get('還沒下', 0)} / {real}")
m2.metric("待結算", st_count.get("待結算", 0))
m3.metric("已進等級分", st_count.get("已結算", 0) + st_count.get(rc.MANUAL, 0))
m4.metric("還沒下", st_count.get("還沒下", 0))

tab_fill, tab_settle, tab_grid = st.tabs(["✏️ 填成績", "⚡ 待結算", "📊 總表"])

# ── 填成績 ──────────────────────────────────────────────────────
with tab_fill:
    st.caption("下完一盤就在「勝方」選勝者，按「💾 儲存」。日期可以不填（會記成今天），"
               "有填的話記到大概哪一天就夠。已進等級分的對局不會出現在這裡。")
    show_all = st.toggle("也顯示已進等級分的對局（只能看）", value=False, key="rk_show_all")
    editable = [g for g in games if rc.status(g, hkeys) in ("還沒下", "待結算") and not rc.is_position(g)]
    view = [g for g in games if rc.status(g, hkeys) != "輪空"] if show_all else editable
    view = sorted(view, key=lambda g: (g["場次"], g["甲籤"]))
    if not view:
        st.success("這個賽事全部下完、也都進等級分了 🎉")
    else:
        df = pd.DataFrame([{
            "場次": g["場次"],
            "日期": date.fromisoformat(g["日期"]) if g["日期"] else None,
            "時段": g.get("時段", "") or "",
            "甲": names.get(g["甲號碼"], "?"),
            "乙": names.get(g["乙號碼"], "?"),
            "勝方": names.get(int(g["勝方號碼"]), "") if str(g["勝方號碼"]).strip() else "（未下）",
            "狀態": rc.status(g, hkeys),
            "_id": f"{g['場次']}|{g['甲籤']}|{g['乙籤']}",
        } for g in view])
        roster_names = sorted({names.get(g["甲號碼"], "?") for g in games} |
                              {names.get(g["乙號碼"], "?") for g in games if g["乙號碼"] != rc.BYE})
        edited = st.data_editor(
            df, hide_index=True, use_container_width=True, key=f"rk_editor_{ev}",
            disabled=["場次", "甲", "乙", "狀態", "_id"] + (["日期", "時段", "勝方"] if show_all else []),
            column_config={
                "_id": None,
                "日期": st.column_config.DateColumn(format="YYYY/MM/DD"),
                "時段": st.column_config.SelectboxColumn(options=["", "上午", "下午"]),
                "勝方": st.column_config.SelectboxColumn(options=["（未下）"] + roster_names, required=True),
            },
        )
        if not show_all and st.button("💾 儲存", type="primary", key="rk_save"):
            by_id = {f"{g['場次']}|{g['甲籤']}|{g['乙籤']}": g for g in games}
            errs, changed = [], 0
            for r in edited.to_dict("records"):
                g = by_id[r["_id"]]
                win = r["勝方"]
                a, b = names.get(g["甲號碼"]), names.get(g["乙號碼"])
                if win not in ("（未下）", a, b):
                    errs.append(f"第{g['場次']}場 {a} vs {b}：勝方「{win}」不是這兩位之一")
                    continue
                new_w = "" if win == "（未下）" else name_to_num[win]
                new_d = "" if r["日期"] is None or pd.isna(r["日期"]) else pd.Timestamp(r["日期"]).date().isoformat()
                if new_w != "" and not new_d:
                    new_d = date.today().isoformat()      # 有結果沒日期：預設今天
                new_t = r["時段"] or ""
                if (str(g["勝方號碼"]), g["日期"], g.get("時段", "")) != (str(new_w), new_d, new_t):
                    g["勝方號碼"], g["日期"], g["時段"] = new_w, new_d, new_t
                    changed += 1
            if errs:
                for e in errs:
                    st.error(e)
            else:
                save_event(ev, games)
                st.session_state.pop(f"rk_editor_{ev}", None)
                st.session_state["rk_result"] = (True, [f"已儲存 {changed} 盤的變更，記得到「⚡ 待結算」按結算"])
                st.rerun()

# ── 待結算 ──────────────────────────────────────────────────────
with tab_settle:
    todo = rc.pending(games, hkeys)
    if not todo:
        st.success("沒有待結算的對局")
    else:
        st.caption("依對局日期排序（等級分要照時間先後算，不是照場次）。結算後這幾盤會自動標成已進等級分；"
                   "在主頁按「復原上一步」，那盤會自動回到這裡。")
        st.dataframe(pd.DataFrame([{
            "日期": f"{g['日期']} {g.get('時段', '')}",
            "場次": f"第{g['場次']}場",
            "勝": names.get(int(g["勝方號碼"])),
            "負": names.get(g["乙號碼"] if int(g["勝方號碼"]) == g["甲號碼"] else g["甲號碼"]),
        } for g in todo]), hide_index=True, use_container_width=True)
        late = rc.out_of_order(games, hkeys, latest_week())
        if late:
            st.warning(f"有 {len(late)} 盤的對局週早於等級分裡已結算的最晚一週（例如補賽、或這週先匯入了正式賽）。"
                       "現在結算會排在後面算，順序略有誤差；影響很小，之後的重播功能會修正。")
        if st.button(f"⚡ 結算這 {len(todo)} 盤", type="primary", key="rk_settle"):
            try:
                pairs, weeks, notes, keys = rc.to_settle(games, hkeys)
            except ValueError as e:
                st.error(str(e))
            else:
                with st.spinner(f"結算 {len(pairs)} 盤…"):
                    ok, msgs = settle_matches(pairs, weeks, "隊內", notes, keys)
                st.session_state["rk_result"] = (ok, [f"✅ 已結算 {len(pairs)} 盤" if ok else "⚠️ 結算失敗，沒有寫入"] + msgs)
                st.rerun()

# ── 總表 ────────────────────────────────────────────────────────
with tab_grid:
    cols, rows, wins = rc.grid(games, names, hkeys)
    slot_cols = cols[1:]
    rows.append(["主分（勝場）"] + [str(wins[int(c.split(" ")[0])]) for c in slot_cols])
    st.dataframe(pd.DataFrame(rows, columns=cols), hide_index=True, use_container_width=True,
                 height=38 * (len(rows) + 1) + 4)
    st.caption("○ 勝　✕ 負　· 還沒下（後面的數字是對手籤號）")
    rank = sorted(slot_cols, key=lambda c: -wins[int(c.split(" ")[0])])
    st.markdown("**目前名次（依主分）**：" + "　".join(
        f"{i + 1}. {c.split(' ', 1)[1]}（{wins[int(c.split(' ')[0])]}）" for i, c in enumerate(rank)))
