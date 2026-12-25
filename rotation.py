"""族群輪動模組 P1：指標計算（規格：族群輪動模組_規格 V0.2）

讀 store/ 的每日精簡資料，輸出三個 CSV 到 out/rotation/：
  stock_signals.csv   個股每日訊號（新高、量能倍數、觀察／稍微觀察）
  group_daily.csv     族群每日指標 G1–G9
  market_daily.csv    市場每日指標 M1–M3

資料限制（P1 已知）：
  - store 只有收盤價、成交金額，沒有開高低與成交股數 → 量能用「成交金額倍數」，
    「收紅」用收盤高於前一日收盤，「收在振幅上半部」先不判斷。
  - 新高用「原始收盤價」（作者也常以未還原股價看新高）。除權息日的 change 欄常是 0，
    不能拿來還原，另以 ex_day 欄標記。
  - store 只保留最近 KEEP 個交易日，240 日新高需要更長歷史，P1 先不算。

用法：python3 rotation.py            # 全部日期
      python3 rotation.py 20261218   # 只印某天摘要
"""
import glob
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
STORE = os.path.join(HERE, "store")
OUT = os.path.join(HERE, "out", "rotation")

# ---- 門檻【量化】：作者沒有給數字，P1 先用第四章量能倍數，P4 回測校正 ----
OBS_HIGH_N = 60        # 觀察類股：收盤創 N 日新高
OBS_VOL_X = 2.0        # 觀察類股：成交金額 ≥ 20 日均額 × X
LIGHT_HIGH_N = 20      # 稍微觀察：收盤創 N 日新高
LIGHT_VOL_X = 1.0      # 稍微觀察：成交金額 ≥ 20 日均額 × X（12/25 校正：作者名單多為短期新高，量不必放大）
VOL_MA_N = 20
MIN_VALUE = 2e8        # 成交金額 < 2 億不列入（12/25 校正：對照作者 8 天名單，召回率 0.69、每天約 33 檔）
COLD_MAX = 4           # M2 冷清日：觀察類股 ≤ 4 檔（12/25 校正：對上作者 11 月 10 個「完全沒有觀察類股」日中的 9 天，誤判 4 天）
MKT_DOWN = -0.01       # 抗跌度：大盤跌超過 1% 的日子


def load_store():
    files = sorted(glob.glob(os.path.join(STORE, "20??-??.csv")))
    d = pd.concat([pd.read_csv(f, dtype={"code": str}) for f in files], ignore_index=True)
    d = d.drop_duplicates(["date", "code"], keep="last")
    return d


def load_groups():
    ind = pd.read_csv(os.path.join(STORE, "industry.csv"), dtype={"code": str})
    ind["industry"] = ind["industry"].astype(str).str.replace(r"業$", "", regex=True)
    rows = [ind[["code", "industry"]].rename(columns={"industry": "group"}).assign(kind="官方")]
    name2code = dict(zip(ind["name"], ind["code"]))
    missing = []
    for fn, key in (("concept_groups.csv", "code"), ("rotation_concepts.csv", "name")):
        p = os.path.join(HERE, fn)
        if not os.path.exists(p):
            continue
        c = pd.read_csv(p, dtype={"code": str})
        if key == "name":
            missing += sorted(set(c["name"]) - set(name2code))
            c["code"] = c["name"].map(name2code)
            c = c.dropna(subset=["code"])
        rows.append(c[["code", "group"]].assign(kind="概念"))
    g = pd.concat(rows, ignore_index=True).drop_duplicates(["code", "group"])
    issued = dict(zip(ind["code"], ind["issued_shares"]))
    names = dict(zip(ind["code"], ind["name"]))
    return g, issued, names, missing


def stock_signals(d):
    d = d.sort_values(["code", "date"]).copy()
    g = d.groupby("code", sort=False)
    d["prev"] = g["close"].shift()
    d["ret"] = d["close"] / d["prev"] - 1
    d["ex_day"] = (d["change"].fillna(0) == 0) & d["prev"].notna() & (d["close"] != d["prev"])
    d.loc[d["ex_day"], "ret"] = np.nan          # 除權息日報酬不可靠
    for n in (LIGHT_HIGH_N, OBS_HIGH_N):
        prior = g["close"].transform(lambda s: s.shift().rolling(n - 1, min_periods=n - 1).max())
        d[f"high{n}"] = (d["close"] > prior).astype(object)
        d.loc[prior.isna(), f"high{n}"] = np.nan
    d["vma20"] = g["value"].transform(lambda s: s.shift().rolling(VOL_MA_N, min_periods=VOL_MA_N).mean())
    d["vol_x"] = d["value"] / d["vma20"]
    up = d["close"] > d["prev"]
    ok = (d["value"] >= MIN_VALUE) & d["vma20"].notna()
    d["obs"] = ok & up & (d[f"high{OBS_HIGH_N}"] == True) & (d["vol_x"] >= OBS_VOL_X)
    d["light"] = ok & up & (d[f"high{LIGHT_HIGH_N}"] == True) & (d["vol_x"] >= LIGHT_VOL_X) & ~d["obs"]
    d["ret5"] = g["close"].transform(lambda s: s / s.shift(5) - 1)
    ma20 = g["close"].transform(lambda s: s.rolling(20, min_periods=20).mean())
    d["below_ma20"] = d["close"] < ma20
    return d


def market_daily(s, groups):
    days = sorted(s["date"].unique())
    obs = s.groupby("date")["obs"].sum().reindex(days, fill_value=0)
    light = s.groupby("date")["light"].sum().reindex(days, fill_value=0)
    m = pd.DataFrame({"date": days, "obs_n": obs.values.astype(int), "light_n": light.values.astype(int)})
    m["no_obs"] = m["obs_n"] <= COLD_MAX   # 「冷清日」，對應作者的「完全沒有觀察類股」
    m["month"] = (m["date"] // 100).astype(int)
    m["no_obs_month"] = m.groupby("month")["no_obs"].cumsum()
    run, streak = 0, []
    for v in m["no_obs"]:
        run = run + 1 if v else 0
        streak.append(run)
    m["no_obs_streak"] = streak
    # M3：上市各產業成交比重前四名與 20 日變化
    off = groups[groups["kind"] == "官方"]
    v = s.merge(off, on="code").groupby(["date", "group"])["value"].sum().unstack(fill_value=0)
    share = v.div(v.sum(axis=1), axis=0) * 100
    delta = share - share.rolling(20, min_periods=20).mean().shift()
    top = []
    for dt in m["date"]:
        if dt not in share.index:
            top.append("")
            continue
        r = share.loc[dt].sort_values(ascending=False).head(4)
        top.append("、".join(f"{k} {r[k]:.0f}%({delta.loc[dt, k]:+.1f})" if pd.notna(delta.loc[dt, k]) else f"{k} {r[k]:.0f}%"
                            for k in r.index))
    m["top_share"] = top
    # 大盤代理：store 沒有加權指數與 0050，用全市場市值加權報酬
    w = s.dropna(subset=["ret", "mcap_prev"])
    mkt = (w["ret"] * w["mcap_prev"]).groupby(w["date"]).sum() / w.groupby("date")["mcap_prev"].sum()
    m["mkt_ret"] = mkt.reindex(days).values
    return m.drop(columns="month"), share, delta


def group_daily(s, groups, issued, names, m, share, delta):
    days = sorted(s["date"].unique())
    mkt = m.set_index("date")["mkt_ret"]
    down_days = set(mkt[mkt <= MKT_DOWN].index)
    sg = s.merge(groups, on="code")
    sg["mcap"] = sg["close"] * sg["code"].map(issued)
    sg["trust_twd"] = sg["trust_net"].fillna(0) * sg["close"]   # store 的 trust_net 是股數
    # 族群成交比重（全市場，含概念族群）
    tot = s.groupby("date")["value"].sum()
    gv = sg.groupby(["group", "date"])["value"].sum().unstack(fill_value=0)
    gshare = gv.div(tot, axis=1) * 100
    gdelta = gshare - gshare.T.rolling(20, min_periods=20).mean().shift().T
    out = []
    by_g = {k: v.set_index("date") for k, v in sg.groupby("group")}
    for grp, df in by_g.items():
        kind = df["kind"].iloc[0]
        prev_leader = None
        trig_hist = []
        for i, dt in enumerate(days):
            if dt not in df.index:
                continue
            today = df.loc[[dt]]
            n = len(today)
            obs = int(today["obs"].sum())
            light = int(today["light"].sum())
            trig = obs + light
            trig_hist.append(trig)
            h20 = today["high20"].dropna()
            h60 = today["high60"].dropna()
            r20 = h20.mean() * 100 if len(h20) else np.nan
            r60 = h60.mean() * 100 if len(h60) else np.nan
            # G4 抗跌度：近 20 日大盤跌 >1% 的日子，族群平均報酬 − 大盤
            win = [x for x in days[max(0, i - 19): i + 1] if x in down_days]
            res = df.loc[df.index.isin(win)]
            g4 = np.nan
            if len(win):
                gr = res.groupby(level=0)["ret"].mean()
                g4 = float((gr - mkt.reindex(gr.index)).mean() * 100)
            # G5 領頭羊：近 20 日內最早創 60 日新高者（同日取成交金額大者）
            w = df.loc[df.index.isin(days[max(0, i - 19): i + 1])]
            hits = w[w["high60"] == True]
            leader, leader_note = "", ""
            if len(hits):
                first = hits.reset_index().sort_values(["date", "value"], ascending=[True, False])
                first = first.drop_duplicates("code")
                # 已跌破月線的早期領頭羊讓位給下一個
                cand = [c for c in first["code"] if not bool(today.loc[today["code"] == c, "below_ma20"].any())]
                if cand:
                    leader = cand[0]
            if leader and prev_leader and leader != prev_leader:
                a = today.loc[today["code"] == prev_leader, "mcap"]
                b = today.loc[today["code"] == leader, "mcap"]
                if len(a) and len(b) and pd.notna(a.iloc[0]) and pd.notna(b.iloc[0]):
                    leader_note = "小→大" if b.iloc[0] > a.iloc[0] else "大→小"
                else:
                    leader_note = "換人"
            # G7 低價股補漲：領頭羊 5 日報酬 ≤ 0，且股價最低 1/3 的 5 日平均報酬 > 其餘
            g7 = False
            if leader:
                lr = today.loc[today["code"] == leader, "ret5"]
                cheap = today.sort_values("close").head(max(1, n // 3))
                rest = today.drop(cheap.index) if n > 2 else today.iloc[0:0]
                if len(lr) and pd.notna(lr.iloc[0]) and lr.iloc[0] <= 0 and len(rest):
                    g7 = bool(cheap["ret5"].mean() > max(0, rest["ret5"].mean()))
            out.append({
                "date": dt, "group": grp, "kind": kind, "n": n,
                "G1_obs": obs, "G1_light": light, "G1_trig": trig,
                "G2_high20_pct": round(r20, 1) if pd.notna(r20) else np.nan,
                "G2_high60_pct": round(r60, 1) if pd.notna(r60) else np.nan,
                "G3_share": round(gshare.loc[grp, dt], 2),
                "G3_share_delta": round(gdelta.loc[grp, dt], 2) if pd.notna(gdelta.loc[grp, dt]) else np.nan,
                "G4_resilience": round(g4, 2) if pd.notna(g4) else np.nan,
                "G5_leader": names.get(leader, leader),
                "G6_handoff": (f"{names.get(prev_leader, prev_leader)}→{names.get(leader, leader)} {leader_note}"
                               if leader_note else ""),
                "G7_cheap_catchup": g7,
                "G8_days10": sum(1 for x in trig_hist[-10:] if x > 0),
                "G9_trust5_e8": round(df["trust_twd"].groupby(level=0).sum().reindex(days[max(0, i - 4): i + 1]).sum() / 1e8, 1),
                "members_trig": "、".join(today.loc[today["obs"] | today["light"], "name"].astype(str)),
            })
            if leader:
                prev_leader = leader
    return pd.DataFrame(out)


def main():
    d = load_store()
    groups, issued, names, missing = load_groups()
    s = stock_signals(d)
    s["mcap_prev"] = s["prev"] * s["code"].map(issued)
    m, share, delta = market_daily(s, groups)
    gd = group_daily(s, groups, issued, names, m, share, delta)
    os.makedirs(OUT, exist_ok=True)
    cols = ["date", "code", "name", "close", "ret", "ex_day", "value", "vol_x", "high20", "high60", "obs", "light", "ret5"]
    s[cols].to_csv(os.path.join(OUT, "stock_signals.csv"), index=False)
    gd.to_csv(os.path.join(OUT, "group_daily.csv"), index=False)
    m.to_csv(os.path.join(OUT, "market_daily.csv"), index=False)
    print(f"days {m['date'].min()}–{m['date'].max()} ({len(m)})  groups {gd['group'].nunique()}")
    if missing:
        print("概念族群找不到名稱：", "、".join(missing))
    if len(sys.argv) > 1:
        dt = int(sys.argv[1])
        print(m[m["date"] == dt].to_string(index=False))
        x = s[(s["date"] == dt) & (s["obs"] | s["light"])]
        print("觀察：", "、".join(x[x["obs"]]["name"]))
        print("稍微：", "、".join(x[x["light"]]["name"]))


if __name__ == "__main__":
    main()
