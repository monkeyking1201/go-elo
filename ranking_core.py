"""
排名賽（隊內循環賽）：對戰模板、每盤狀態、總表。
不依賴 Streamlit / Google Sheets，可單獨測試。

試算表「排名賽」每盤一列：
  賽事, 場次, 日期, 時段, 甲籤, 乙籤, 甲號碼, 乙號碼, 勝方號碼, 狀態
  乙籤 = 0 代表輪空；勝方號碼空白 = 還沒下；狀態「已手動輸入」= 系統上線前已用舊方式輸入
是否已結算一律看 History 有沒有這盤的匯入鍵——在主頁按「復原上一步」，這盤會自動回到待結算。
"""

from datetime import date

import elo_core as core

SHEET_COLS = ["賽事ID", "賽事", "場次", "日期", "時段", "甲籤", "乙籤", "甲號碼", "乙號碼", "勝方號碼", "狀態"]
MANUAL = "已手動輸入"
BYE = 0

# 紙本成績表印好的 10 籤對戰順序（新銳隊排名賽用的就是這張）：第 r 場的五組
TEMPLATE_10 = [
    [(1, 10), (2, 9), (3, 8), (4, 7), (5, 6)],
    [(1, 9), (2, 7), (3, 6), (4, 5), (8, 10)],
    [(1, 8), (2, 5), (3, 4), (6, 10), (7, 9)],
    [(1, 7), (2, 3), (4, 10), (5, 9), (6, 8)],
    [(1, 6), (2, 10), (3, 9), (4, 8), (5, 7)],
    [(1, 5), (2, 8), (3, 7), (4, 6), (9, 10)],
    [(1, 4), (2, 6), (3, 5), (7, 10), (8, 9)],
    [(1, 3), (2, 4), (5, 10), (6, 9), (7, 8)],
    [(1, 2), (3, 10), (4, 9), (5, 8), (6, 7)],
]


def schedule(n_slots: int) -> list:
    """回傳每場的籤號對戰 [[(a,b),...], ...]。9 或 10 人用紙本模板（9 人時 10 號＝輪空）；其他人數用循環法"""
    if n_slots in (9, 10):
        return TEMPLATE_10
    n = n_slots + (n_slots % 2)          # 奇數補一個輪空籤
    slots = list(range(1, n + 1))
    rounds = []
    for _ in range(n - 1):
        rounds.append([(slots[i], slots[n - 1 - i]) for i in range(n // 2)])
        slots = [slots[0]] + [slots[-1]] + slots[1:-1]
    return rounds


def new_event_id(now=None) -> str:
    """不會變的賽事 ID（匯入鍵用它，賽事改名也不影響）"""
    from datetime import datetime
    return "R" + (now or datetime.now()).strftime("%Y%m%d%H%M%S")


def build_event(name: str, roster: dict, event_id: str = None) -> list:
    """
    roster: {籤號: 選手號碼}（籤號沒有人 = 輪空）
    回傳要寫進「排名賽」的列（dict）
    """
    n = max(roster)
    event_id = event_id or new_event_id()
    rows = []
    for r, pairs in enumerate(schedule(n), start=1):
        for a, b in pairs:
            pa, pb = roster.get(a), roster.get(b)
            if pa is None and pb is None:
                continue
            if pa is None:          # 讓輪空永遠放在乙
                a, b, pa, pb = b, a, pb, pa
            rows.append({"賽事ID": event_id, "賽事": name, "場次": r, "日期": "", "時段": "",
                         "甲籤": a, "乙籤": b if pb is not None else BYE,
                         "甲號碼": pa, "乙號碼": pb if pb is not None else BYE,
                         "勝方號碼": "", "狀態": ""})
    return rows


def game_key(g: dict) -> str:
    a, b = sorted([int(g["甲號碼"]), int(g["乙號碼"])])
    return f"排名賽|{g.get('賽事ID') or g['賽事']}|第{int(g['場次'])}場|{a}-{b}"


def status(g: dict, history_keys: set) -> str:
    """輪空 / 還沒下 / 待結算 / 已結算 / 已手動輸入"""
    if int(g["乙號碼"] or 0) == BYE:
        return "輪空"
    if str(g.get("狀態", "")).strip() == MANUAL:
        return MANUAL
    if str(g.get("勝方號碼", "")).strip() == "":
        return "還沒下"
    return "已結算" if game_key(g) in history_keys else "待結算"


def _date_key(g):
    d = str(g.get("日期", "")).strip()
    return (d or "9999-99-99", 0 if g.get("時段") == "上午" else 1, int(g["場次"]))


def pending(games: list, history_keys: set) -> list:
    """待結算的盤，依日期、上下午、場次排序（Elo 要照時間順序算）"""
    return sorted([g for g in games if status(g, history_keys) == "待結算"], key=_date_key)


def to_settle(games: list, history_keys: set):
    """回傳 settle_matches 需要的 (pairs, weeks, notes, keys)；沒填日期的盤以今天計"""
    todo = pending(games, history_keys)
    # 結算前逐盤重新驗證（試算表可能被直接改過，不能只靠填成績頁面的檢查）
    errs, seen = [], set()
    for g in todo:
        tag = f"第{g['場次']}場"
        d = str(g.get("日期", "")).strip()
        if d:
            try:
                if date.fromisoformat(d) > date.today():
                    errs.append(f"{tag} 日期 {d} 在未來")
            except ValueError:
                errs.append(f"{tag} 日期「{d}」格式不對")
        if str(g["勝方號碼"]).strip() not in (str(g["甲號碼"]), str(g["乙號碼"])):
            errs.append(f"{tag} 勝方不是對局雙方之一")
        k = game_key(g)
        if k in seen:
            errs.append(f"{tag} 同一盤出現兩列")
        seen.add(k)
    if errs:
        raise ValueError("請先修正：" + "；".join(errs))
    pairs, weeks, notes, keys = [], [], [], []
    for g in todo:
        w = int(g["勝方號碼"])
        a, b = int(g["甲號碼"]), int(g["乙號碼"])
        if w not in (a, b):
            raise ValueError(f"第{g['場次']}場的勝方不是對局雙方之一")
        pairs.append((w, b if w == a else a))
        d = str(g.get("日期", "")).strip()
        # 沒填日期就當作今天（教練：主要看分數和狀態，日期記到「哪一週」就夠）
        weeks.append(core.week_monday(date.fromisoformat(d) if d else date.today()).isoformat())
        notes.append(f"{g['賽事']} 第{g['場次']}場")
        keys.append(game_key(g))
    return pairs, weeks, notes, keys


def out_of_order(games: list, history_keys: set, latest_week: str) -> list:
    """待結算裡、對局週早於 History 最晚對局週的盤（照時間應該更早算，順序已經倒流）"""
    out = []
    for g in pending(games, history_keys):
        d = str(g.get("日期", "")).strip()
        try:
            if latest_week and core.week_monday(date.fromisoformat(d)).isoformat() < latest_week:
                out.append(g)
        except ValueError:
            pass
    return out


def grid(games: list, names: dict, history_keys: set):
    """
    跟紙本一樣的總表：列＝場次，欄＝籤號（選手），格子＝「○ 7」「✕ 3」「輪空」「· 5」(還沒下)
    回傳 (欄名 list, 列 list, 主分 dict{籤號: 勝場})
    """
    slots = {}
    for g in games:
        slots[int(g["甲籤"])] = int(g["甲號碼"])
        if int(g["乙號碼"] or 0) != BYE:
            slots[int(g["乙籤"])] = int(g["乙號碼"])
    order = sorted(slots)
    cols = [f"{s} {names.get(slots[s], '?')}" for s in order]
    n_rounds = max(int(g["場次"]) for g in games)
    table = {r: {s: "" for s in order} for r in range(1, n_rounds + 1)}
    wins = {s: 0 for s in order}
    for g in games:
        r, sa, sb = int(g["場次"]), int(g["甲籤"]), int(g["乙籤"])
        if int(g["乙號碼"] or 0) == BYE:
            table[r][sa] = "輪空"
            continue
        w = str(g.get("勝方號碼", "")).strip()
        if w == "":
            table[r][sa], table[r][sb] = f"· {sb}", f"· {sa}"
        else:
            a_won = int(w) == int(g["甲號碼"])
            table[r][sa] = f"{'○' if a_won else '✕'} {sb}"
            table[r][sb] = f"{'✕' if a_won else '○'} {sa}"
            wins[sa if a_won else sb] += 1
    rows = []
    for r in range(1, n_rounds + 1):
        d = next((str(g.get("日期", "")) for g in games if int(g["場次"]) == r and str(g.get("日期", "")).strip()), "")
        t = next((str(g.get("時段", "")) for g in games if int(g["場次"]) == r and str(g.get("時段", "")).strip()), "")
        rows.append([f"第{r}場 {d[5:].replace('-', '/') if d else ''}{t}"] + [table[r][s] for s in order])
    return ["場次"] + cols, rows, wins


# ─── 第八次排名賽：照片辨識結果（Muse 已核對）─────────────────────────────
SEED_NAME = "2026 新銳隊第八次排名賽"
SEED_ROSTER = {1: "鄭予皓", 2: "陳映嘉", 3: "白昕卉", 4: "吳彥諶", 5: "黃柏人",
               6: "陳天宸", 7: "陳品樺", 8: "楊昕潔", 9: "吳君成"}
# 場次: (日期, 時段, {(甲籤,乙籤): 勝方籤})
SEED_RESULTS = {
    1: ("", "", {(2, 9): 2, (3, 8): 3, (4, 7): 4, (5, 6): 5}),
    4: ("2026-12-03", "上午", {(1, 7): 1, (2, 3): 2, (5, 9): 5, (6, 8): 6}),
    5: ("2026-12-03", "下午", {(1, 6): 1, (3, 9): 3, (4, 8): 4, (5, 7): 7}),
    6: ("2026-12-09", "上午", {(1, 5): 1, (2, 8): 2, (3, 7): 7}),
    7: ("2026-12-04", "下午", {(1, 4): 1, (2, 6): 2, (3, 5): 3, (8, 9): 9}),
    8: ("2026-12-07", "上午", {(1, 3): 1, (2, 4): 2, (6, 9): 9}),
    9: ("2026-12-10", "上午", {(1, 2): 2, (4, 9): 4, (5, 8): 5}),
}
# 2026-12-14 和 History 對帳＋教練確認：
#   第四、五場 8 盤＋第七場鄭予皓勝吳彥諶：12/7 那批都有 → 已手動輸入
#   第一場（紙上沒打勾）：教練說沒打勾的就是沒輸入 → 待結算
#   第七場另外 3 盤：History 找不到，教練同意以對帳為準 → 待結算
SEED_MANUAL = {(4, 1, 7), (4, 2, 3), (4, 5, 9), (4, 6, 8),
               (5, 1, 6), (5, 3, 9), (5, 4, 8), (5, 5, 7),
               (7, 1, 4)}


def seed_event(name_to_num: dict) -> list:
    roster = {s: name_to_num[n] for s, n in SEED_ROSTER.items()}
    rows = build_event(SEED_NAME, roster, event_id="R20261214-新銳8")
    for g in rows:
        r = int(g["場次"])
        if r not in SEED_RESULTS:
            continue
        d, t, res = SEED_RESULTS[r]
        g["日期"], g["時段"] = d, t
        pair = (g["甲籤"], g["乙籤"])
        win = res.get(pair) or res.get(pair[::-1])
        if win:
            g["勝方號碼"] = roster[win]
            if (r, min(pair), max(pair)) in SEED_MANUAL:
                g["狀態"] = MANUAL
    return rows
