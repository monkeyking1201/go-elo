"""
批次新增預測：解析「日期｜賽事｜我方｜對手｜讀秒｜開賽時間」，對上選手、算勝率。
給每日排程助手（或教練）一次送進多盤用。不依賴 Streamlit / Google Sheets。
"""

import re
from datetime import date, datetime, time

import goratings as gr

DEFAULT_START = time(12, 0)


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
        line = raw.strip()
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
        out.append(row)
    return out


def resolve(rows: list, players: list, opponents: list, gr_players: list, correction: int):
    """
    players: 選手表 [{"號碼","姓名","等級分","類型"}]（教練自己的分數，台灣選手用這個）
    opponents: 對手庫 [{"id","name","nationality","rating","is_estimate","birth_year","gr_id"}]
    gr_players: goratings 名單；correction: 國際賽預測時加在外國對手身上的校正（教練決定只在預測時用）
    每列補上 me_num/me_rating/opp_rating/opp_source/category/... 或 error
    """
    pl = {gr.norm(p["姓名"]): p for p in players if p.get("類型") != "代號"}
    op = {}
    for o in opponents:
        op.setdefault(gr.norm(o["name"]), []).append(o)
    for r in rows:
        if r["error"]:
            continue
        me = pl.get(gr.norm(r["me"]))
        if not me:
            r["error"] = f"選手表找不到我方選手「{r['me']}」"
            continue
        r.update(me_num=int(me["號碼"]), me_name=str(me["姓名"]), me_rating=int(me["等級分"]))
        key = gr.norm(r["opp"])
        if key in pl:                                    # 國內：對手也在選手表，用教練的分數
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
            hits = [g for g in gr_players if gr.norm(g["name_zh"]) == key or (g.get("name_en") and gr.norm(g["name_en"]) == key)]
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


def dedup_key(d: date, me: str, opp: str) -> str:
    return f"{d.isoformat()}|{gr.norm(me)}|{gr.norm(opp)}"


def is_pre_game(d: date, start, now: datetime) -> bool:
    return now < datetime.combine(d, start or DEFAULT_START)
