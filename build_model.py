"""
Claude 預測模型：從 goratings 對局紀錄＋海峰成績資料庫重算分數，輸出網站用的 claude_model.json。
用法：python build_model.py goratings_games.csv.gz 海峰成績.xlsx out_dir
模型（v1）：Elo（新人前 20 盤 K=48、之後 K=24）＋ 池間尺度校正（國家兩兩截距，學習率 0.003、上限 ±0.6）
           ＋ 個人斜率（遇強則強／穩定度，學習率 0.03、L2 0.01）。全部按時間線上更新，不偷看。
"""
import gzip, io, json, math, sys, itertools
import numpy as np, pandas as pd

VERSION = "v1"
K, K_NEW, N_NEW, START = 24, 48, 20, 1500
LR_W, W_CAP, LR_B, LAM_B = 0.003, 0.6, 0.03, 0.01


def load_goratings(path):
    txt = gzip.open(path, "rt", encoding="utf-8").read()
    body, pl = txt.split("\n#PLAYERS ")
    P = json.loads(pl)
    df = pd.read_csv(io.StringIO(body), dtype={"pid": str, "oid": str})
    df["a"] = df[["pid", "oid"]].min(axis=1); df["b"] = df[["pid", "oid"]].max(axis=1)
    df["a_win"] = ((df.pid == df.a) & (df.win == 1)) | ((df.oid == df.a) & (df.win == 0))
    c1 = df[df.pid == df.a].groupby(["date", "a", "b", "a_win"]).size()
    c2 = df[df.pid == df.b].groupby(["date", "a", "b", "a_win"]).size()
    cnt = pd.concat([c1, c2], axis=1).fillna(0).max(axis=1).astype(int).rename("n").reset_index()
    g = cnt.loc[cnt.index.repeat(cnt.n)].drop(columns="n")
    g["src"] = "gr"
    return g, P


def map_haifong(xlsx, P):
    from pypinyin import pinyin, Style
    import opencc
    t2s = opencc.OpenCC("t2s")
    norm = lambda s: t2s.convert(str(s)).replace(" ", "").replace("　", "")
    zh = {}
    for k, v in P["zh"].items():
        zh.setdefault(norm(v), []).append(k)
    py = {}
    for k, v in P["name"].items():
        if P["cc"].get(k) == "tw":
            py.setdefault(v.lower().replace(" ", "").replace("-", ""), []).append(k)
    special = {"黑嘉嘉": "Joanne Missingham"}

    def to_id(n):
        z = zh.get(norm(n), [])
        if len(z) == 1:
            return z[0]
        if n in special:
            hits = [k for k, v in P["name"].items() if v == special[n]]
            if len(hits) == 1:
                return hits[0]
        found = set()
        for combo in itertools.product(*pinyin(n, style=Style.NORMAL, heteronym=True)):
            found.update(py.get("".join(combo), []))
        return found.pop() if len(found) == 1 else "HF:" + n

    h = pd.read_excel(xlsx, dtype=str)
    h = h[h["勝方"].notna()]
    h["date"] = [f"{int(y)}-{int(d.split('.')[0]):02d}-{int(d.split('.')[1]):02d}" for y, d in zip(h["年份"], h["日期"])]
    names = pd.concat([h["執黑"], h["執白"]]).unique()
    idmap = {n: to_id(n) for n in names}
    rows = []
    for _, r in h.iterrows():
        x, y = idmap[r["執黑"]], idmap[r["執白"]]
        if r["勝方"] not in (r["執黑"], r["執白"]) or x == y:
            continue
        a, b = min(x, y), max(x, y)
        winner = idmap[r["勝方"]]
        rows.append({"date": r["date"], "a": a, "b": b, "a_win": winner == a, "src": "hf"})
    hf = pd.DataFrame(rows)
    for n, i in idmap.items():
        if i.startswith("HF:"):
            P["cc"].setdefault(i, "tw")
    return hf, idmap


def combine(g, hf):
    """同一天同兩人：goratings 已有幾盤就從海峰扣掉幾盤（去重），其餘補進來"""
    key = ["date", "a", "b"]
    gc = g.groupby(key).size().rename("ng")
    hf = hf.copy(); hf["k"] = hf.groupby(key).cumcount()
    hf = hf.join(gc, on=key); hf["ng"] = hf["ng"].fillna(0)
    add = hf[hf.k >= hf.ng].drop(columns=["k", "ng"])
    allg = pd.concat([g, add], ignore_index=True).sort_values("date", kind="stable").reset_index(drop=True)
    return allg, len(add), int((hf.k < hf.ng).sum())


def run(games, CC):
    R, N, W, Bt = {}, {}, {}, {}
    out = np.empty((len(games), 3))
    for i, (a, b, y) in enumerate(zip(games.a.values, games.b.values, games.a_win.values.astype(float))):
        ra, rb, na, nb = R.get(a, START), R.get(b, START), N.get(a, 0), N.get(b, 0)
        e = 1 / (1 + 10 ** ((rb - ra) / 400)); d = (ra - rb) / 400
        ca, cb = CC.get(a, "?"), CC.get(b, "?")
        k = (ca, cb) if ca < cb else (cb, ca); sgn = 1 if ca < cb else -1
        w = W.get(k, 0.0) if ca != cb else 0.0
        ba, bb = Bt.get(a, 0.0), Bt.get(b, 0.0)
        q = 1 / (1 + math.exp(-(d * math.log(10) + sgn * w - (ba + bb) * d)))
        out[i] = (e, q, min(na, nb))
        r = y - q
        if ca != cb:
            W[k] = max(-W_CAP, min(W_CAP, w + LR_W * sgn * r))
        Bt[a] = ba + LR_B * (r * (-d) - LAM_B * ba); Bt[b] = bb + LR_B * (r * (-d) - LAM_B * bb)
        ka = K_NEW if na < N_NEW else K; kb = K_NEW if nb < N_NEW else K
        R[a] = ra + ka * (y - e); R[b] = rb - kb * (y - e); N[a] = na + 1; N[b] = nb + 1
    return out, dict(R=R, N=N, W=W, Bt=Bt)


def brier(p, y): return float(((p - y) ** 2).mean())


if __name__ == "__main__":
    gz, xlsx, outdir = sys.argv[1:4]
    g, P = load_goratings(gz)
    hf, idmap = map_haifong(xlsx, P)
    games, n_add, n_dup = combine(g, hf)
    CC = P["cc"]
    out, S = run(games, CC)
    y = games.a_win.values.astype(float)
    test = (games.date.values >= "2018-01-01") & (out[:, 2] >= 20)
    tw = np.array([CC.get(a) == "tw" or CC.get(b) == "tw" for a, b in zip(games.a, games.b)])
    rep = {"games": len(games), "haifong_added": n_add, "haifong_dup": n_dup,
           "test_all": [int(test.sum()), brier(out[test, 0], y[test]), brier(out[test, 1], y[test])],
           "test_tw": [int((test & tw).sum()), brier(out[test & tw, 0], y[test & tw]), brier(out[test & tw, 1], y[test & tw])]}
    # 網站用：名字（繁中、英文、海峰原名）→ id
    import opencc
    s2t = opencc.OpenCC("s2t")
    names = {}
    for k, v in P["zh"].items():
        names.setdefault(s2t.convert(v).replace(" ", ""), k)
    for n, i in idmap.items():
        names.setdefault(n, i)
    for k, v in P["name"].items():
        names.setdefault(v.lower(), k)
    model = {"version": VERSION, "built": games.date.max(), "R": {k: round(v, 1) for k, v in S["R"].items()},
             "N": S["N"], "Bt": {k: round(v, 4) for k, v in S["Bt"].items() if abs(v) > 1e-4},
             "W": {f"{a}|{b}": round(v, 4) for (a, b), v in S["W"].items()},
             "CC": {k: v for k, v in CC.items() if k in S["R"]}, "names": names, "report": rep}
    json.dump(model, open(f"{outdir}/claude_model.json", "w"), ensure_ascii=False, separators=(",", ":"))
    print(json.dumps(rep, ensure_ascii=False))
