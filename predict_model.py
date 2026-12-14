"""
Claude 的預測模型（預測層）。只讀分數、不回寫分數。

每個版本都要先在 walk-forward 回測裡贏過基準 Elo（而且台灣相關子集也要贏）才會換上。
每盤存檔時記下 model_version，之後換模型不會回頭改舊預測。

v0-elo：還沒有通過回測的修正項，先等於系統 Elo 勝率（國際賽含預測校正）。
"""

MODEL_VERSION = "v0-elo"


def claude_prob(elo_prob: float, **features) -> float:
    """回傳我方／甲方勝率（%）。features 先保留給之後的修正項（選手截距、近況、讀秒制…）。"""
    return round(float(elo_prob), 1)
