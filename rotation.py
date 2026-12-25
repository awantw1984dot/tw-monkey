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

MARKET = {}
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
    ind["industry"] = ind["industry"].astype(str).str.replace(r"(?<!工)業$", "", regex=True)  # 上市「業」、上櫃無「業」統一；保留「工業」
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
    MARKET.update(dict(zip(ind["code"], ind["market"])))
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
    # M3：上市各產業成交比重前四名與 20 日變化（作者看上市）
    off = groups[(groups["kind"] == "官方") & (groups["code"].map(MARKET) == "上市")]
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


# ======================= P2：狀態判定與報表 =======================
ST_ORDER = ["過熱", "共振", "擴散", "醞釀", "單兵", "退潮", ""]
ST_COLOR = {"過熱": "#6d28d9", "共振": "#b3261e", "擴散": "#d9822b", "醞釀": "#2e8b57",
            "單兵": "#8a8a85", "退潮": "#3b6fb6", "": "transparent"}
CO_MIN = 40.0      # 共振：創 20 日高比例 ≥ 40%（P4 校正：30→40，雜訊少三成、案例全中）
HOT_MIN = 60.0     # 過熱：創 20 日高比例 ≥ 60%（P4 校正：50→60）
CO_MIN_BIG = 25.0  # 成分股 ≥ 50 檔的大族群：創 20 日高比例 ≥ 25%（P4 校正：20→25）
EBB_KEEP = 15      # 退潮狀態最多保留 15 天
SOLO_MAX = 10.0    # 單兵：只有 1 檔觸發且創高比例 < 10%
EBB_DAYS = 5       # 退潮：曾經活躍，連 5 日沒有觸發
MIN_N = 5          # 成分股少於 5 檔的族群不判狀態
SKIP = {"其他", "其他電子", "存託憑證"}


def add_states(gd):
    gd = gd.sort_values(["group", "date"]).copy()
    states, days_in = [], []
    for grp, df in gd.groupby("group", sort=False):
        st, run, active, quiet, pos_run = "", 0, False, 0, 0
        for _, r in df.iterrows():
            prev = st
            trig, r20 = r["G1_trig"], r["G2_high20_pct"]
            r20 = 0 if pd.isna(r20) else r20
            dlt = r["G3_share_delta"]
            pos_run = pos_run + 1 if (pd.notna(dlt) and dlt > 0) else 0
            quiet = quiet + 1 if trig == 0 else 0
            if r["n"] < MIN_N or grp in SKIP:
                new = ""
            elif prev == "退潮" and not (trig >= 2 and r["G1_obs"] >= 1 and r20 >= CO_MIN):
                if trig >= 1 and pd.notna(dlt) and dlt > 0:
                    new = "醞釀"
                else:
                    new = "退潮" if run < EBB_KEEP else ""
                if new != "退潮":
                    active = False
            elif (r20 >= HOT_MIN or bool(r["G7_cheap_catchup"])) and trig >= 2 and prev in ("共振", "擴散", "過熱"):
                new = "過熱"          # 不能從無直接跳過熱，要先共振過
            elif trig >= 2 and r["G1_obs"] >= 1 and (r20 >= CO_MIN or (r["n"] >= 50 and r20 >= CO_MIN_BIG)):
                new = "擴散" if prev in ("共振", "擴散", "過熱") and (pos_run >= 3 or "小→大" in str(r["G6_handoff"])) else "共振"
            elif prev in ("共振", "擴散", "過熱") and quiet < EBB_DAYS:
                new = prev if trig > 0 else ("擴散" if prev == "過熱" else prev)
            elif active and quiet >= EBB_DAYS:
                new = "退潮"
            elif trig == 1 and r20 < SOLO_MAX:
                new = "單兵"
            elif trig >= 1 and pd.notna(dlt) and dlt > 0:
                new = "醞釀"
            else:
                new = ""
            if new in ("共振", "擴散", "過熱"):
                active = True
            if new == "" and prev == "退潮":
                active = False
            run = run + 1 if new == prev else 1
            st = new
            states.append(st)
            days_in.append(run if st else 0)
    gd["state"], gd["state_days"] = states, days_in
    return gd


def _sign(x, d=1):
    if pd.isna(x):
        return "—"
    c = "var(--buy)" if x > 0 else ("var(--sell)" if x < 0 else "var(--fg2)")
    return f'<b style="color:{c}">{x:+.{d}f}</b>'


def changes(gd, dt):
    days = sorted(gd["date"].unique())
    k = days.index(dt)
    if k == 0:
        return []
    a = gd[gd["date"] == dt].set_index("group")
    b = gd[gd["date"] == days[k - 1]].set_index("group")
    out = []
    for g, r in a.iterrows():
        p = b["state"].get(g, "")
        if r["state"] == p:
            if "小→大" in str(r["G6_handoff"]) and r["state"] in ("共振", "擴散"):
                out.append(("交棒", f"{g}：領頭羊 {r['G6_handoff'].replace(' 小→大', '')}（小股本 → 大股本）"))
            continue
        if r["state"] in ("共振", "擴散") and p not in ("共振", "擴散", "過熱"):
            out.append(("新進", f"{g}進入{r['state']}（觸發 {r['G1_trig']}／{r['n']}，創 20 日高 {r['G2_high20_pct']:.0f}%）"))
        elif r["state"] == "過熱":
            why = "低價股補漲" if r["G7_cheap_catchup"] else f"族群內創高比例 {r['G2_high20_pct']:.0f}%"
            out.append(("警示", f"{g}過熱：{why}"))
        elif r["state"] == "退潮":
            out.append(("跌出", f"{g}：連 {EBB_DAYS} 日沒有觸發，轉為退潮"))
    order = {"警示": 0, "新進": 1, "交棒": 2, "跌出": 3}
    return sorted(out, key=lambda x: order[x[0]])


TAG = {"新進": "#b3261e", "警示": "#6d28d9", "交棒": "#d9822b", "跌出": "#8a8a85"}
CSS = """<style>
.rt h3{font-size:14px;margin:14px 0 6px;color:var(--fg2)}
.rt .box{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px;margin:8px 0}
.rt .kp{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}
.rt .kp b{font-size:22px;display:block} .rt .kp span{font-size:12px;color:var(--fg2)}
.rt .row{display:flex;justify-content:space-between;font-size:13px;padding:2px 0}
.rt .gc{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px;margin:8px 0}
.rt .gh{display:flex;justify-content:space-between;align-items:center;gap:8px}
.rt .gh b{font-size:16px} .rt .gh small{color:var(--fg2);font-weight:400;font-size:12px;margin-left:4px}
.rt .chip{font-size:12px;font-weight:700;color:#fff;padding:2px 10px;border-radius:999px;white-space:nowrap}
.rt .m4{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:4px;margin:6px 0;font-size:11px;color:var(--fg2)}
.rt .m4 b{display:block;font-size:15px;color:var(--fg);font-variant-numeric:tabular-nums}
.rt .ln{font-size:13px} .rt .ft{font-size:12px;color:var(--fg2)}
.rt .ch{display:flex;gap:8px;align-items:flex-start;font-size:13px;line-height:1.5;margin:4px 0}
.rt .ch i{font-style:normal;font-size:11px;font-weight:700;color:#fff;padding:1px 7px;border-radius:6px;flex:0 0 auto;margin-top:2px}
.rt .gl{font-size:13px;line-height:1.5;margin:6px 0} .rt .gl span{display:block;font-size:11px;color:var(--fg2)}
</style>"""


def render_section(m, gd, s, dt, heat_href="rotation.html"):
    mr = m[m["date"] == dt].iloc[0]
    today = gd[gd["date"] == dt]
    act = today[today["state"].isin(["過熱", "共振", "擴散", "醞釀", "退潮"])].copy()
    act = act[~((act["state"] == "退潮") & (act["state_days"] > 10))]
    act["o"] = act["state"].map(ST_ORDER.index)
    act = act.sort_values(["o", "G1_trig"], ascending=[True, False])
    act = pd.concat([act[act["state"] != "醞釀"], act[act["state"] == "醞釀"].head(4)])
    h = [CSS, '<section class="rt">', "<h2>族群輪動</h2>",
         f'<p class="note">狀態只描述資金位置，不是買賣訊號｜<a href="{heat_href}">族群熱力圖 →</a></p>']
    # A
    tops = "".join(f'<div class="row"><span>{t.split(" ")[0]}</span><span>{t.split(" ", 1)[1]}</span></div>'
                   for t in str(mr["top_share"]).split("、") if " " in t)
    h.append('<h3>A　市場溫度</h3><div class="box"><div class="kp">'
             f'<div><b>{int(mr["obs_n"])}</b><span>觀察類股</span></div>'
             f'<div><b>{int(mr["light_n"])}</b><span>稍微觀察</span></div>'
             f'<div><b style="color:var(--info)">{int(mr["no_obs_month"])} 天</b><span>本月冷清日</span></div></div>'
             f'<div class="ft" style="margin-top:8px">上市成交比重（括號為與 20 日平均之差）</div>{tops}</div>')
    # B
    h.append("<h3>B　族群狀態</h3>")
    if not len(act):
        h.append('<div class="box ft">今天沒有族群進入醞釀以上的狀態</div>')
    for _, r in act.iterrows():
        c = ST_COLOR[r["state"]]
        border = f"border:2px solid {c}" if r["state"] in ("共振", "過熱") else ""
        kind = '<small>自訂</small>' if r["kind"] == "概念" else ""
        r20 = "—" if pd.isna(r["G2_high20_pct"]) else f'{r["G2_high20_pct"]:.0f}%'
        lead = r["G5_leader"] if isinstance(r["G5_leader"], str) and r["G5_leader"] else "—"
        hand = f'（{r["G6_handoff"]}）' if isinstance(r["G6_handoff"], str) and r["G6_handoff"] else ""
        h.append(f'<div class="gc" style="{border}"><div class="gh"><b>{r["group"]}{kind}</b>'
                 f'<span class="chip" style="background:{c}">{r["state"]}・第 {int(r["state_days"])} 天</span></div>'
                 f'<div class="m4"><div><b>{int(r["G1_trig"])}/{int(r["n"])}</b>觸發</div><div><b>{r20}</b>創 20 日高</div>'
                 f'<div>{_sign(r["G3_share_delta"])}比重 Δ</div><div>{_sign(r["G4_resilience"])}抗跌</div></div>'
                 f'<div class="ln">領頭羊：{lead}{hand}</div>'
                 f'<div class="ft">投信 5 日 {r["G9_trust5_e8"]:+.1f} 億（參考）</div></div>')
    # C
    ch = changes(gd, dt)
    h.append('<h3>C　今日變化</h3><div class="box">')
    h.append("".join(f'<div class="ch"><i style="background:{TAG[t]}">{t}</i><div>{x}</div></div>' for t, x in ch)
             or '<div class="ft">沒有狀態變化</div>')
    h.append("</div>")
    # D
    x = s[(s["date"] == dt) & (s["obs"] | s["light"])].copy()
    grp1 = gd[gd["date"] == dt][["group", "kind"]]
    gm = GROUPS.merge(grp1, on=["group", "kind"])
    pref = gm.sort_values("kind").drop_duplicates("code", keep="last")  # 有概念族群就用概念
    x["group"] = x["code"].map(dict(zip(pref["code"], pref["group"]))).fillna("未分類")

    def lst(df):
        out = []
        for g, v in df.groupby("group"):
            out.append((len(v), f'<div class="gl"><span>{g}</span>{"、".join(v["name"])}</div>'))
        return "".join(t for _, t in sorted(out, key=lambda z: -z[0])) or '<div class="ft">無</div>'
    h.append(f'<h3>D　觀察類股名單</h3><div class="box"><div class="ln"><b>觀察（{int(x["obs"].sum())}）</b></div>{lst(x[x["obs"]])}'
             f'<div class="ln" style="margin-top:8px"><b>稍微觀察（{int(x["light"].sum())}）</b></div>{lst(x[x["light"]])}</div>')
    h.append("</section>")
    return "\n".join(h)


def render_heatmap(gd, n_days=60):
    days = sorted(gd["date"].unique())[-n_days:]
    w = gd[gd["date"].isin(days)]
    active = w[w["state"].isin(["過熱", "共振", "擴散", "醞釀", "退潮"])]
    last_hot = active[active["state"].isin(["過熱", "共振", "擴散"])].groupby("group")["date"].max()
    grps = list(last_hot.sort_values(ascending=False).index)
    grps += [g for g in active["group"].unique() if g not in grps][:10]
    piv = w.pivot(index="group", columns="date", values="state").reindex(grps)
    cols = len(days)
    head = "".join(f'<div class="d">{str(d)[4:6]}/{str(d)[6:]}</div>' if i % 5 == 0 else '<div></div>' for i, d in enumerate(days))
    rows = []
    for g in grps:
        cells = "".join(f'<div class="c" style="background:{ST_COLOR.get(piv.loc[g, d] if pd.notna(piv.loc[g, d]) else "", "transparent")}" '
                        f'title="{g} {d} {piv.loc[g, d] if pd.notna(piv.loc[g, d]) else "無"}"></div>' for d in days)
        rows.append(f'<div class="hn">{g}</div>{cells}')
    leg = "".join(f'<span><i style="background:{ST_COLOR[k]}"></i>{k}</span>' for k in ["醞釀", "擴散", "共振", "過熱", "單兵", "退潮"])
    return f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>族群輪動熱力圖</title><style>
:root{{--bg:#fcfcfb;--fg:#0b0b0b;--fg2:#52514e;--line:#e4e3df;--card:#fff;--empty:#ecece7}}
@media (prefers-color-scheme:dark){{:root{{--bg:#1a1a19;--fg:#f0efec;--fg2:#c3c2b7;--line:#383835;--card:#222220;--empty:#2c2c2a;color-scheme:dark}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,"PingFang TC","Noto Sans TC",sans-serif}}
main{{max-width:1200px;margin:0 auto;padding:16px}} h1{{font-size:20px;margin:4px 0}} .sub{{color:var(--fg2);font-size:12px}}
.wrap{{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px;margin-top:12px}}
.g{{display:grid;grid-template-columns:110px repeat({cols},minmax(10px,1fr));gap:2px;min-width:calc(110px + {cols}*12px)}}
.hn{{font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;line-height:18px;position:sticky;left:0;background:var(--card)}}
.c{{height:18px;border-radius:2px;background-color:var(--empty)}} .c[style*="transparent"]{{background:var(--empty)!important}}
.d{{font-size:10px;color:var(--fg2);white-space:nowrap;overflow:visible}}
.leg{{display:flex;gap:14px;flex-wrap:wrap;font-size:12px;color:var(--fg2);margin-top:10px}} .leg i{{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:4px;vertical-align:-1px}}
</style></head><body><main><h1>族群輪動熱力圖</h1>
<div class="sub">近 {cols} 個交易日（{days[0]}–{days[-1]}）｜每格是當天的族群狀態｜由上往下看紅色往哪裡移動＝資金接棒順序｜<a href="./">← 回日報</a></div>
<div class="wrap"><div class="g"><div></div>{head}{"".join(rows)}</div></div><div class="leg">{leg}</div>
<p class="sub">狀態只描述資金位置，不是買賣訊號。</p></main></body></html>"""


def summary_json(gd, m, dt):
    today = gd[gd["date"] == dt]
    hot = today[today["state"].isin(["過熱", "共振", "擴散"])].sort_values("G1_trig", ascending=False)
    mr = m[m["date"] == dt].iloc[0]
    return {"date": int(dt), "obs_n": int(mr["obs_n"]), "light_n": int(mr["light_n"]),
            "cold_days_month": int(mr["no_obs_month"]),
            "changes": [{"type": t, "text": x} for t, x in changes(gd, dt)],
            "active": [{"group": r["group"], "state": r["state"], "days": int(r["state_days"])} for _, r in hot.iterrows()]}


GROUPS = None


def main():
    d = load_store()
    global GROUPS
    groups, issued, names, missing = load_groups()
    GROUPS = groups
    s = stock_signals(d)
    s["mcap_prev"] = s["prev"] * s["code"].map(issued)
    m, share, delta = market_daily(s, groups)
    gd = add_states(group_daily(s, groups, issued, names, m, share, delta))
    os.makedirs(OUT, exist_ok=True)
    cols = ["date", "code", "name", "close", "ret", "ex_day", "value", "vol_x", "high20", "high60", "obs", "light", "ret5"]
    s[cols].to_csv(os.path.join(OUT, "stock_signals.csv"), index=False)
    gd.to_csv(os.path.join(OUT, "group_daily.csv"), index=False)
    m.to_csv(os.path.join(OUT, "market_daily.csv"), index=False)
    print(f"days {m['date'].min()}–{m['date'].max()} ({len(m)})  groups {gd['group'].nunique()}")
    if missing:
        print("概念族群找不到名稱：", "、".join(missing))
    last = int(m["date"].max())
    import json
    with open(os.path.join(OUT, "section.html"), "w", encoding="utf-8") as f:
        f.write(render_section(m, gd, s, last))
    with open(os.path.join(OUT, "rotation.html"), "w", encoding="utf-8") as f:
        f.write(render_heatmap(gd))
    with open(os.path.join(OUT, "rotation_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary_json(gd, m, last), f, ensure_ascii=False, indent=1)
    if len(sys.argv) > 1:
        dt = int(sys.argv[1])
        print(m[m["date"] == dt].to_string(index=False))
        x = s[(s["date"] == dt) & (s["obs"] | s["light"])]
        print("觀察：", "、".join(x[x["obs"]]["name"]))
        print("稍微：", "、".join(x[x["light"]]["name"]))


if __name__ == "__main__":
    main()
