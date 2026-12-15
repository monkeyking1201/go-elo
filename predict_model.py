"""
Claude 的預測模型（預測層）。只讀分數、不回寫分數。

分數是 Claude 自己從 goratings 全部對局＋海峰成績資料庫按時間重算的（model/claude_model.json，每週更新），
加上「池間尺度校正」（各國棋手池之間的落差）與「個人斜率」（遇強則強／穩定度）。
每個修正項都在 walk-forward 回測裡贏過基準 Elo 才採用；每盤存檔時記下 model_version，換模型不會回頭改舊預測。
找不到選手時退回基準 Elo 勝率，版本記為「v1-退回Elo」。
"""
import json
import math
import os
from functools import lru_cache

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = next((p for p in (os.path.join(HERE, "model", "claude_model.json"), os.path.join(HERE, "claude_model.json"))
                   if os.path.isfile(p)), os.path.join(HERE, "model", "claude_model.json"))   # 放在 model/ 或專案根目錄都可以
MODEL_VERSION = "v1"


@lru_cache(maxsize=1)
def _model():
    try:
        with open(MODEL_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def model_info() -> dict:
    m = _model()
    return {"version": m["version"], "built": m["built"]} if m else {"version": "（沒有模型檔）", "built": ""}


def _norm(s: str) -> str:
    return str(s).replace(" ", "").replace("　", "")


def _find(m, name: str = "", gid: str = ""):
    gid = str(gid or "")
    if gid.startswith("GR:") and gid[3:] in m["R"]:
        return gid[3:]
    n = _norm(name)
    for key in (n, n.lower()):
        if key in m["names"] and m["names"][key] in m["R"]:
            return m["names"][key]
    try:
        import goratings as gr                         # 簡體／繁體互轉再找一次
        t = gr.display_name({"name_zh": n, "cc": "cn"})
        if t in m["names"] and m["names"][t] in m["R"]:
            return m["names"][t]
    except Exception:
        pass
    return None


def claude_prob(elo_prob: float, a_name: str = "", b_name: str = "", a_id: str = "", b_id: str = ""):
    """回傳 (甲方勝率 %, 版本)。"""
    m = _model()
    if not m:
        return round(float(elo_prob), 1), "v1-退回Elo"
    a, b = _find(m, a_name, a_id), _find(m, b_name, b_id)
    if not a or not b or a == b:
        return round(float(elo_prob), 1), "v1-退回Elo"
    d = (m["R"][a] - m["R"][b]) / 400
    ca, cb = m["CC"].get(a, "?"), m["CC"].get(b, "?")
    w = 0.0
    if ca != cb:
        k = f"{min(ca, cb)}|{max(ca, cb)}"
        w = m["W"].get(k, 0.0) * (1 if ca < cb else -1)
    z = d * math.log(10) + w - (m["Bt"].get(a, 0.0) + m["Bt"].get(b, 0.0)) * d
    return round(100 / (1 + math.exp(-z)), 1), m["version"]
