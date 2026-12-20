"""
批次新增預測：解析「日期｜賽事｜我方｜對手｜讀秒｜開賽時間｜Muse勝率」，對上選手、算勝率。
給每日排程助手（或教練）一次送進多盤用。不依賴 Streamlit / Google Sheets。
"""

import re
from datetime import date, datetime, time, timedelta, timezone

import goratings as gr

DEFAULT_START = time(12, 0)
TW = timezone(timedelta(hours=8))   # 比賽時間都是台灣時間；雲端伺服器是 UTC，一律換算


def now_tw() -> datetime:
    """台灣現在時間（不帶時區，方便跟「日期＋開賽時間」直接比）"""
    return datetime.now(TW).replace(tzinfo=None)


def _clean(raw: str) -> str:
    """貼上的文字先統一字元（相容漢字→標準字），之後存進表的名字才對得上"""
    return gr.fix_chars(raw).strip()


def parse_date(s: str, today: date) -> date:
    nums = [int(x) for x in re.findall(r"\d+", s)]
    if len(nums) >= 3 and nums[0] > 1900:
        return date(nums[0], nums[1], nums[2])
    if len(nums) == 2:
        d = date(today.year, nums[0], nums[1])
        # 12 月時寫「1/3」指的是明年
        return date(today.year + 1, nums[0], nums[1]) if (today - d).days > 180 else d
    raise ValueError(f"看不懂日期「{s}」")


def parse_time(s: str):
    m = re.search(r"(\d{1,2})[:：](\d{2})", s or "")
    return time(int(m.group(1)), int(m.group(2))) if m else None


def parse_lines(text: str, today: date) -> list:
    """每行：日期｜賽事｜我方選手｜對手｜讀秒制(選填)｜開賽時間(選填)；分隔可用 | ｜ tab"""
    out = []
    for i, raw in enumerate(text.splitlines(), start=1):
        line = _clean(raw)
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in re.split(r"[|｜\t]", line)]
        row = {"line": i, "raw": line, "error": ""}
        if len(parts) < 4:
            row["error"] = "欄位不足（至少要：日期｜賽事｜我方｜對手）"
            out.append(row)
            continue
        try:
            row["date"] = parse_date(parts[0], today)
        except ValueError as e:
            row["error"] = str(e)
        row["event"], row["me"], row["opp"] = parts[1], parts[2], parts[3]
        row["time_control"] = parts[4] if len(parts) > 4 and parts[4] else "慢棋"
        row["start"] = parse_time(parts[5]) if len(parts) > 5 else None
        row["muse"] = None                                  # 第 7 欄（選填）：Muse 給「我方／甲方」的勝率 0–100
        if len(parts) > 6 and parts[6]:
            m = re.search(r"\d+(?:\.\d+)?", parts[6])
            if not m or not 0 <= float(m.group()) <= 100:
                row["error"] = row["error"] or f"Muse 勝率「{parts[6]}」要是 0–100 的數字"
            else:
                row["muse"] = float(m.group())
        out.append(row)
    return out


NAT_CODE = {"台": "台灣", "中": "中國", "韓": "韓國", "日": "日本"}


def split_manual(name: str):
    """「蕭正浩@台3300」→ ("蕭正浩", "台灣", 3300)：名單上找不到的人，手動給國籍與分數（例如 goratings 個人頁的最新分數）"""
    m = re.match(r"^(.+?)@([台中韓日])(\d{4})$", gr.fix_chars(name).strip())
    if not m:
        return str(name).strip(), None, None
    return m.group(1).strip(), NAT_CODE[m.group(2)], int(m.group(3))


def _gr_unique(gr_players: list, key: str):
    hits = [g for g in gr_players if gr.norm(g["name_zh"]) == key or (g.get("name_en") and gr.norm(g["name_en"]) == key)]
    return hits


def resolve(rows: list, players: list, opponents: list, gr_players: list, correction: int):
    """
    players: 選手表 [{"號碼","姓名","等級分","類型"}]（教練自己的分數，台灣選手用這個）
    opponents: 對手庫 [{"id","name","nationality","rating","is_estimate","birth_year","gr_id"}]
    gr_players: goratings 名單；correction: 國際賽預測時加在外國對手身上的校正（教練決定只在預測時用）
    三種情況：
      我方在選手表 → 原本流程（國內／國際）
      只有對手在選手表 → 兩邊對調再走原本流程（Muse 勝率跟著翻成 100−x）
      兩邊都不在選手表 → 觀察組：兩位都要在 goratings 唯一對上，用 goratings 原始分，不校正、不進對手庫
    """
    pl = {gr.norm(p["姓名"]): p for p in players if p.get("類型") != "代號"}
    op = {}
    for o in opponents:
        op.setdefault(gr.norm(o["name"]), []).append(o)
    for r in rows:
        if r["error"]:
            continue
        r["swapped"] = False
        me_n, me_nat, me_r = split_manual(r["me"])
        op_n, op_nat, op_r = split_manual(r["opp"])
        if gr.norm(me_n) not in pl and (gr.norm(op_n) in pl or (op_nat == "台灣" and me_nat != "台灣")):
            r["me"], r["opp"], r["swapped"] = r["opp"], r["me"], True
            me_n, me_nat, me_r, op_n, op_nat, op_r = op_n, op_nat, op_r, me_n, me_nat, me_r
            if r.get("muse") is not None:
                r["muse"] = round(100 - r["muse"], 1)
        me = pl.get(gr.norm(me_n))
        if not me:                                       # 我方不在選手表：兩邊都用 goratings（或手動分數）
            sides = []
            for nm, nat, rt in ((me_n, me_nat, me_r), (op_n, op_nat, op_r)):
                if rt is not None:
                    sides.append({"id": "", "name": nm, "nat": nat, "rating": rt, "src": "手動分數"})
                    continue
                hits = _gr_unique(gr_players, gr.norm(nm))
                if len(hits) != 1:
                    r["error"] = (f"goratings 有 {len(hits)} 位「{nm}」，請改寫成完整姓名或英文名" if hits
                                  else f"選手表和 goratings 都找不到「{nm}」（可寫成「{nm}@台3300」手動給國籍和分數）")
                    break
                g = hits[0]
                sides.append({"id": g["id"], "name": gr.display_name(g), "nat": gr.CC_NAME.get(g["cc"], "其他"),
                              "rating": int(g["rating"]), "src": "goratings"})
            if r["error"]:
                continue
            a, b = sides
            if b["nat"] == "台灣" and a["nat"] != "台灣":   # 台灣選手一律當甲方
                a, b = b, a
                r["swapped"] = not r["swapped"]
                if r.get("muse") is not None:
                    r["muse"] = round(100 - r["muse"], 1)
            tw_rel = "台灣" in (a["nat"], b["nat"])
            r.update(me_num="", me_id=f"GR:{a['id']}" if a["id"] else "", me_name=a["name"], me_rating=a["rating"],
                     opp_name=b["name"], opp_rating=b["rating"], opp_nat=b["nat"], me_nat=a["nat"], opp_est=False,
                     opp_source=("goratings" if b["src"] == "goratings" else "手動分數") + ("" if tw_rel else "（觀察組）"),
                     category=("國際" if a["nat"] != b["nat"] else "國內") if tw_rel else "觀察",
                     corr=0, opp_id=f"GR:{b['id']}" if b["id"] else "", opp_by=0)
            continue
        r["me"], r["opp"] = me_n, op_n
        r.update(me_num=int(me["號碼"]), me_name=str(me["姓名"]), me_rating=int(me["等級分"]))
        key = gr.norm(r["opp"])
        if op_r is not None:                             # 手動給的國籍和分數
            intl = op_nat != "台灣"
            r.update(opp_name=op_n, opp_rating=op_r, opp_nat=op_nat, opp_est=False, opp_source="手動分數",
                     category="國際" if intl else "國內", corr=correction if intl else 0, opp_id="", opp_by=0)
        elif key in pl:                                    # 國內：對手也在選手表，用教練的分數
            p = pl[key]
            r.update(opp_name=str(p["姓名"]), opp_rating=int(p["等級分"]), opp_nat="台灣", opp_est=False,
                     opp_source="選手表", category="國內", corr=0, opp_id=f"P{int(p['號碼'])}", opp_by=0)
        elif len(op.get(key, [])) == 1:                  # 對手庫已有
            o = op[key][0]
            intl = o.get("nationality") != "台灣"
            r.update(opp_name=o["name"], opp_rating=int(o["rating"]), opp_nat=o.get("nationality", ""),
                     opp_est=bool(o.get("is_estimate")), opp_source="對手庫", category="國際" if intl else "國內",
                     corr=correction if intl else 0, opp_id=o["id"], opp_by=int(o.get("birth_year") or 0))
        elif len(op.get(key, [])) > 1:
            r["error"] = f"對手庫有 {len(op[key])} 位「{r['opp']}」，請到預測頁手動選"
            continue
        else:                                            # goratings：名字要完全對上、而且只有一位
            hits = _gr_unique(gr_players, key)
            if len(hits) != 1:
                r["error"] = (f"goratings 有 {len(hits)} 位「{r['opp']}」，請到預測頁用搜尋確認" if hits
                              else f"選手表、對手庫、goratings 都找不到「{r['opp']}」")
                continue
            g = hits[0]
            nat = gr.CC_NAME.get(g["cc"], "其他")
            intl = nat != "台灣"
            r.update(opp_name=gr.display_name(g), opp_rating=int(g["rating"]), opp_nat=nat, opp_est=False,
                     opp_source="goratings（新增到對手庫）", category="國際" if intl else "國內",
                     corr=correction if intl else 0, opp_id="", opp_by=0, gr=g)
    return rows


def parse_results(text: str, today: date) -> list:
    """賽果：每行「日期｜甲｜乙｜勝者姓名」（甲乙順序不拘）"""
    out = []
    for i, raw in enumerate(text.splitlines(), start=1):
        line = _clean(raw)
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in re.split(r"[|｜\t]", line)]
        row = {"line": i, "raw": line, "error": ""}
        if len(parts) < 4:
            row["error"] = "欄位不足（要：日期｜甲｜乙｜勝者）"
        else:
            try:
                row["date"] = parse_date(parts[0], today)
            except ValueError as e:
                row["error"] = str(e)
            row["a"], row["b"], row["winner"] = parts[1], parts[2], parts[3]
            if gr.norm(row["winner"]) not in (gr.norm(row["a"]), gr.norm(row["b"])):
                row["error"] = row["error"] or "勝者必須是甲或乙其中一位"
        out.append(row)
    return out


def match_results(results: list, matches: list) -> list:
    """
    對上預測表還沒結果的列：同日、兩人姓名（繁簡正規化）相同、順序不拘。
    一則賽果只對到一列、一列只被一則賽果對到才填；其餘回報待確認。不放寬日期。
    回傳 [{"line","match_id","result","note"}]，result 是「台灣選手勝／對手勝」（觀察組＝甲方勝／乙方勝）
    """
    open_rows = [m for m in matches if not m.get("actual_result")]
    cand = {}
    for r in results:
        if r["error"]:
            continue
        pair = {gr.norm(r["a"]), gr.norm(r["b"])}
        cand[r["line"]] = [m for m in open_rows if str(m.get("date", ""))[:10] == r["date"].isoformat()
                           and {gr.norm(m["taiwan_name"]), gr.norm(m["opp_name"])} == pair]
    used = {}
    for ln, ms in cand.items():
        for m in ms:
            used.setdefault(m["id"], []).append(ln)
    out = []
    for r in results:
        if r["error"]:
            out.append({"line": r["line"], "match_id": "", "result": "", "note": "⚠️ " + r["error"]})
            continue
        ms = cand[r["line"]]
        if len(ms) != 1:
            out.append({"line": r["line"], "match_id": "", "result": "",
                        "note": "⚠️ 預測表沒有這盤（或已有結果）" if not ms else f"⚠️ 對到 {len(ms)} 盤，請手動填"})
            continue
        m = ms[0]
        if len(used[m["id"]]) > 1:
            out.append({"line": r["line"], "match_id": "", "result": "", "note": "⚠️ 同一盤被多則賽果對到，請手動填"})
            continue
        res = "台灣選手勝" if gr.norm(r["winner"]) == gr.norm(m["taiwan_name"]) else "對手勝"
        out.append({"line": r["line"], "match_id": m["id"], "result": res,
                    "note": f"✅ {m['taiwan_name']} vs {m['opp_name']}：{r['winner']} 勝"})
    return out


def dedup_key(d: date, me: str, opp: str) -> str:
    return f"{d.isoformat()}|{gr.norm(me)}|{gr.norm(opp)}"


def is_pre_game(d: date, start, now: datetime) -> bool:
    return now < datetime.combine(d, start or DEFAULT_START)


# ─── 賽前修訂：還沒開賽、還沒賽果的盤，改 muse_prob／start_time／time_control 其中一格 ───────
REV_FIELDS = ("muse_prob", "start_time", "time_control")
REV_HDRS = ["修訂時間", "對局日期", "賽事", "甲方", "乙方", "欄位", "原值", "新值", "原因", "修訂者", "Matches列", "match_id"]


def parse_revisions(text: str, today: date) -> list:
    """每行：日期｜甲｜乙｜欄位｜新值｜原因｜修訂者(選填)。甲乙順序不拘（muse_prob 的新值是給「這一行的甲」的勝率）"""
    out = []
    for i, raw in enumerate(text.splitlines(), start=1):
        line = _clean(raw)
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in re.split(r"[|｜\t]", line)]
        row = {"line": i, "raw": line, "error": ""}
        out.append(row)
        if len(parts) < 6 or not all(parts[:6]):
            row["error"] = "欄位不足（要：日期｜甲｜乙｜欄位｜新值｜原因，原因不能空白）"
            continue
        try:
            row["date"] = parse_date(parts[0], today)
        except ValueError as e:
            row["error"] = str(e)
            continue
        row["a"], row["b"], row["field"], val, row["reason"] = parts[1], parts[2], parts[3].lower(), parts[4], parts[5]
        row["by"] = parts[6] if len(parts) > 6 and parts[6] else "App 賽前修訂"
        if row["field"] not in REV_FIELDS:
            row["error"] = f"欄位「{parts[3]}」只能是 {'、'.join(REV_FIELDS)}"
        elif row["field"] == "muse_prob":
            m = re.fullmatch(r"(\d+(?:\.\d+)?)%?", val)
            if not m or not 0 <= float(m.group(1)) <= 100:
                row["error"] = f"muse_prob 新值「{val}」要是 0–100 的數字"
            else:
                row["value"] = float(m.group(1))
        elif row["field"] == "start_time":
            t = parse_time(val)
            if not t:
                row["error"] = f"start_time 新值「{val}」要寫成 時:分，例如 10:00"
            else:
                row["value"] = t.strftime("%H:%M")
        else:
            row["value"] = val
    return out


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def plan_revisions(revs: list, matches: list, now: datetime) -> list:
    """
    對上預測表：同日、兩人相同（順序不拘、繁簡與相容漢字都統一）、而且只對到一盤。
    已有賽果、已過開賽時間（台灣時間）的不改。甲乙跟表上相反時，muse_prob 換成 100−新值。
    matches 每列要有 id、date、taiwan_name、opp_name、actual_result、start_time、muse_prob、time_control、_row。
    回傳 [{line, ok, note, match_id, row, field, old, new, ...}]
    """
    out, seen = [], {}
    for r in revs:
        item = {"line": r["line"], "ok": False, "note": "", "match_id": "", "row": "", "field": r.get("field", ""),
                "old": "", "new": "", "reason": r.get("reason", ""), "by": r.get("by", ""),
                "date": r["date"].isoformat() if r.get("date") else "", "event": "", "a": "", "b": ""}
        out.append(item)
        if r["error"]:
            item["note"] = "⚠️ " + r["error"]
            continue
        pair = {gr.norm(r["a"]), gr.norm(r["b"])}
        cands = [m for m in matches if str(m.get("date", ""))[:10] == item["date"]
                 and {gr.norm(m["taiwan_name"]), gr.norm(m["opp_name"])} == pair]
        if len(cands) != 1:
            item["note"] = "⚠️ 預測表沒有這盤（同日同兩人）" if not cands else f"⚠️ 對到 {len(cands)} 盤，請手動改"
            continue
        m = cands[0]
        item.update(match_id=m["id"], row=m.get("_row", ""), event=m.get("event", ""),
                    a=m["taiwan_name"], b=m["opp_name"])
        key = (m["id"], r["field"])
        if key in seen:
            item["note"] = f"⚠️ 跟第 {seen[key]} 行改同一格，只能留一行"
            continue
        seen[key] = r["line"]
        if m.get("actual_result"):
            item["note"] = "⚠️ 已經有賽果，不能改"
            continue
        start = parse_time(str(m.get("start_time") or "")) or DEFAULT_START
        if now >= datetime.combine(r["date"], start):
            item["note"] = f"⚠️ 已過開賽時間 {start.strftime('%H:%M')}（台灣時間），不能改"
            continue
        swapped = gr.norm(r["a"]) != gr.norm(m["taiwan_name"])
        new = r["value"]
        if r["field"] == "muse_prob" and swapped:
            new = round(100 - new, 1)
        old = m.get(r["field"])
        old = "" if old is None else old
        if r["field"] == "muse_prob":
            new = int(new) if float(new).is_integer() else new
            o = _num(old)
            old = ("" if o is None else (int(o) if o.is_integer() else o))
            same = o is not None and abs(o - float(new)) < 1e-9
        else:
            same = str(old).strip() == str(new)
        item.update(old=old, new=new)
        if same:
            item["note"] = "— 新值跟原值一樣，不用改"
            continue
        item["ok"] = True
        item["note"] = (f"✅ {m['taiwan_name']} vs {m['opp_name']}：{r['field']} {old if old != '' else '（空）'} → {new}"
                        + ("（甲乙順序跟表上相反，已換成 100−新值）" if swapped and r["field"] == "muse_prob" else ""))
    return out
