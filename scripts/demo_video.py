"""Demo video for the pitch: reads ClickHouse (ssh_* tables, latest backtest) and renders an MP4 with captions.

Usage (repo root, .env or CLICKHOUSE_* env vars set):
    python scripts/demo_video.py --out soc_demo.mp4 [--network 1.2.3.0/24 --origin "2018-01-03 14:00"] [--fps 30]

Needs matplotlib and imageio-ffmpeg (bundled ffmpeg). Scenes: title, data, backtest replay, scoreboard, risk board,
agent proposal (illustrative mock-up), closing.
"""
import argparse
import pathlib
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.patches import FancyBboxPatch, Rectangle  # noqa: E402

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from hack import data  # noqa: E402
from soc import campaigns  # noqa: E402

W, H, DPI = 1920, 1080, 100
BG, PANEL, FG, MUTED, GRID = "#0d1117", "#161b22", "#e6edf3", "#8b949e", "#30363d"
BLUE, ORANGE, BAND, RED = "#58a6ff", "#f5a623", "#f5a623", "#ff5c5c"
GREEN, ACT, WATCH, OK = "#3fb950", "#ff5c5c", "#f5a623", "#6e7681"
LEVEL_COLOR = {"act": ACT, "watch": WATCH, "ok": OK}
# backtest example shown by default (a campaign that turns from watch to act in the held-out week), if present
DEFAULT_EXAMPLE = ("218.87.109.0/24", "2018-01-03 21:00:00")
SWEEP_HOURS = 8

plt.rcParams.update({
    "font.family": ["Segoe UI", "DejaVu Sans"], "text.color": FG, "axes.labelcolor": MUTED,
    "xtick.color": MUTED, "ytick.color": MUTED, "axes.edgecolor": GRID, "axes.facecolor": BG,
    "figure.facecolor": BG, "font.size": 18,
})


# ---------------------------------------------------------------- data

def load(c, network=None, origin=None, run_id=None):
    q = lambda sql, **p: c.query(sql, parameters=p or None).result_rows
    d = {}
    bt = c.query_df("SELECT * FROM ssh_backtests ORDER BY created DESC LIMIT 1" if not run_id else
                    "SELECT * FROM ssh_backtests WHERE run_id = %(r)s", parameters={"r": run_id} if run_id else None)
    d["bt"] = bt.iloc[0].to_dict()
    run = d["bt"]["run_id"]
    thr = float(d["bt"]["threshold"])
    d["raw_lines"] = q("SELECT count() FROM ssh_raw")[0][0]
    d["events"] = q("SELECT count() FROM ssh_events")[0][0]
    d["all_networks"] = q("SELECT count() FROM ssh_networks")[0][0]
    hourly = c.query_df("SELECT network, ts, failed FROM ssh_hourly ORDER BY ts")
    m = hourly.pivot(index="ts", columns="network", values="failed").astype(float).fillna(0)
    m.index = pd.DatetimeIndex(m.index).tz_localize(None)
    d["m"] = m.asfreq("h", fill_value=0)
    d["top"] = list(d["m"].sum().sort_values(ascending=False).index[:4])

    # backtest example: a window that escalated (actual 6 h total >= threshold) with the campaign already running
    w = c.query_df("""SELECT network, origin, sum(actual) AS actual, sum(median) AS med, sum(q90) AS hi,
                             any(persistence) * count() AS pers
                      FROM ssh_forecasts WHERE run_id = %(r)s AND kind = 'backtest'
                      GROUP BY network, origin HAVING actual >= %(t)s ORDER BY network, origin""",
                   parameters={"r": run, "t": thr})
    w["origin"] = pd.to_datetime(w["origin"]).dt.tz_localize(None)
    mm = d["m"]
    w["before"] = [mm[n].loc[o - pd.Timedelta(hours=5):o].sum() for n, o in zip(w.network, w.origin)]
    w = w[w.before > 0]
    net0, org0 = (network, origin) if network and origin else DEFAULT_EXAMPLE
    pick = w[(w.network == net0) & (w.origin == pd.Timestamp(org0))]
    if pick.empty and network:
        raise SystemExit(f"no at-risk window for {network} at {origin}")
    if pick.empty:
        # caught by the median, a few hours into the campaign, closest median
        cand = w[(w.med >= thr) & (w.before < w.actual)].copy()
        cand = cand if not cand.empty else w.copy()
        cand["err"] = (cand.med - cand.actual).abs() / cand.actual
        pick = cand.sort_values("err")
    d["ex_network"], d["ex_origin"] = pick.iloc[0].network, pick.iloc[0].origin
    fc = c.query_df("""SELECT origin, step, q10, median, q90, actual FROM ssh_forecasts
                       WHERE run_id = %(r)s AND network = %(n)s ORDER BY origin, step""",
                    parameters={"r": run, "n": d["ex_network"]})
    fc["origin"] = pd.to_datetime(fc["origin"]).dt.tz_localize(None)
    d["ex_fc"] = fc
    o = d["ex_origin"]
    d["ex_evidence"] = q("""SELECT uniqExact(ip), uniqExactIf(user, kind IN ('invalid_user', 'failed_invalid_user')),
                                   groupUniqArrayIf(5)(user, user != '')
                            FROM ssh_events WHERE network = %(n)s AND ts > %(a)s AND ts < %(b)s""",
                         n=d["ex_network"], a=(o - pd.Timedelta(hours=5)).to_pydatetime(),
                         b=(o + pd.Timedelta(hours=1)).to_pydatetime())[0]
    d["ex_accepted"] = q("SELECT accepted FROM ssh_networks WHERE network = %(n)s", n=d["ex_network"])[0][0]
    # backtest counted per campaign (overlapping at-risk windows merged into episodes), see soc/campaigns.py
    _, _, total, windows, per_rule = campaigns.run(run, c)
    d["camp"] = dict(total=total, windows=windows, median=per_rule["median (act)"], q90=per_rule["q90 (watch)"],
                     pers=per_rule["persistence"])
    risk = c.query_df("SELECT * FROM ssh_risk")
    risk["origin"] = pd.to_datetime(risk["origin"]).dt.tz_localize(None)
    d["risk"] = risk
    return d


# ---------------------------------------------------------------- drawing helpers

def ease(x):
    x = min(max(x, 0.0), 1.0)
    return 1 - (1 - x) ** 3


def fade(t, start, dur=0.5):
    return ease((t - start) / dur)


def text(fig, x, y, s, size=24, color=FG, alpha=1.0, weight="normal", ha="left", va="center", **kw):
    if alpha <= 0:
        return None
    return fig.text(x, y, s, fontsize=size, color=color, alpha=alpha, weight=weight, ha=ha, va=va, **kw)


def box(fig, x, y, w, h, color=PANEL, edge=GRID, alpha=1.0, lw=1.5, r=0.012):
    fig.patches.append(FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0,rounding_size={r}",
                                      transform=fig.transFigure, facecolor=color, edgecolor=edge,
                                      linewidth=lw, alpha=alpha, figure=fig))


def title(fig, t, s, sub=None):
    a = fade(t, 0.1)
    text(fig, 0.05, 0.92, s, size=40, weight="bold", alpha=a)
    if sub:
        text(fig, 0.05, 0.865, sub, size=22, color=MUTED, alpha=fade(t, 0.4))


def style_axes(ax):
    ax.grid(True, color=GRID, lw=0.8, alpha=0.7)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.tick_params(labelsize=16)


def fmt_int(x):
    return f"{int(round(x)):,}"


# ---------------------------------------------------------------- scenes (fig, t, dur, d)

def s_title(fig, t, dur, d):
    text(fig, 0.5, 0.60, "SOC on-call agent", size=34, color=MUTED, ha="center", alpha=fade(t, 0.2))
    text(fig, 0.5, 0.50, "Forecast which SSH attacks escalate", size=62, weight="bold", ha="center",
         alpha=fade(t, 0.5))
    text(fig, 0.5, 0.38, "We forecast the escalation of campaigns that started, not when attacks begin.",
         size=28, color=ORANGE, ha="center", alpha=fade(t, 1.6))
    text(fig, 0.5, 0.20, "Mistral Timestral  ·  ClickHouse  ·  Mistral agents  ·  Langfuse", size=22,
         color=MUTED, ha="center", alpha=fade(t, 2.6))


def s_data(fig, t, dur, d):
    m = d["m"]
    title(fig, t, "Real SSH logs, one server, 4 weeks",
          f"Loghub OpenSSH · {m.index[0]:%b %d %Y} to {m.index[-1]:%b %d %Y} (UTC) · failed login attempts per hour")
    steps = [(f"{fmt_int(d['raw_lines'])}", "raw log lines"),
             ("ClickHouse", f"parsed in SQL · {fmt_int(d['events'])} events with an IP"),
             (f"{m.shape[1]} networks", f"top /24 sources of {fmt_int(d['all_networks'])} · {len(m)} hours each")]
    for i, (big, small) in enumerate(steps):
        a = fade(t, 0.8 + i * 1.0)
        y = 0.64 - i * 0.20
        box(fig, 0.05, y - 0.07, 0.28, 0.14, alpha=a, edge=BLUE if i == 1 else GRID)
        text(fig, 0.07, y + 0.022, big, size=34, weight="bold", alpha=a, color=BLUE if i == 1 else FG)
        text(fig, 0.07, y - 0.035, small, size=17, color=MUTED, alpha=a)
        if i < 2:
            text(fig, 0.19, y - 0.10, "↓", size=28, color=MUTED, alpha=fade(t, 1.3 + i * 1.0), ha="center")
    # hourly series of the top networks, revealed left to right
    reveal = ease((t - 1.5) / (dur - 4.0))
    n = max(2, int(len(m) * reveal))
    top = d["top"]
    for i, net in enumerate(top):
        ax = fig.add_axes([0.39, 0.655 - i * 0.175, 0.57, 0.14])
        s = m[net]
        ax.fill_between(s.index[:n], s.values[:n], color=BLUE, alpha=0.35, lw=0)
        ax.plot(s.index[:n], s.values[:n], color=BLUE, lw=1.4)
        ax.set_xlim(m.index[0], m.index[-1])
        ax.set_ylim(0, s.max() * 1.1)
        style_axes(ax)
        ax.yaxis.set_major_locator(plt.MaxNLocator(3))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d"))
        if i < len(top) - 1:
            ax.set_xticklabels([])
        ax.text(0.01, 0.88, f"{net}  ·  {fmt_int(s.sum())} failed attempts", transform=ax.transAxes,
                fontsize=17, color=FG, va="top")
    text(fig, 0.39, 0.06, "Bursty campaigns: quiet for days, then hundreds of attempts an hour.",
         size=22, color=FG, alpha=fade(t, dur - 4.5))


def s_replay(fig, t, dur, d):
    thr = float(d["bt"]["threshold"])
    net, o_final = d["ex_network"], d["ex_origin"]
    fc = d["ex_fc"]
    s = d["m"][net]
    origins = [o for o in sorted(fc.origin.unique()) if o_final - pd.Timedelta(hours=SWEEP_HOURS) <= o <= o_final]
    sweep, per = dur - 7.0, None
    per = sweep / len(origins)
    k = min(int(max(t - 1.0, 0) / per), len(origins) - 1)
    p = 1.0 if t - 1.0 >= sweep else ((t - 1.0) - k * per) / per if t >= 1.0 else 0.0
    if t < 1.0:
        k, p = 0, 0.0
    o = origins[k]
    f = fc[fc.origin == o].sort_values("step")
    ts = o + pd.to_timedelta(f.step.values, unit="h")
    x0, x1 = o_final - pd.Timedelta(hours=40), o_final + pd.Timedelta(hours=7)
    win = s.loc[x0:x1]
    fall = fc[fc.origin.isin(origins)]
    ymax = max(win.max(), np.percentile(fall.q90, 95), fall["median"].max()) * 1.18

    title(fig, t, "Backtest replay: the model only sees the past",
          f"Network {net} · held-out week · forecast origin moves hour by hour · next 6 h")
    ax = fig.add_axes([0.06, 0.18, 0.62, 0.61])
    style_axes(ax)
    hist = s.loc[x0:o]
    ax.plot(hist.index, hist.values, color=BLUE, lw=2.6, label="history (what the model sees)")
    ax.fill_between(hist.index, hist.values, color=BLUE, alpha=0.15, lw=0)
    a_fc = ease(p / 0.35) if t >= 1.0 else 0.0
    xs = np.concatenate([[o], ts])
    last = s.loc[o]
    ax.fill_between(xs, np.concatenate([[last], f.q10.values]), np.concatenate([[last], f.q90.values]),
                    color=BAND, alpha=0.25 * a_fc, lw=0, label="q10 to q90")
    ax.plot(xs, np.concatenate([[last], f["median"].values]), color=ORANGE, lw=3, ls="--", alpha=a_fc,
            label="forecast median")
    rev = (p - 0.4) / 0.45 if t >= 1.0 else 0.0
    nrev = int(np.clip(rev, 0, 1) * len(ts) + 1e-9)
    if nrev > 0:
        ax.plot(np.concatenate([[o], ts[:nrev]]), np.concatenate([[last], f.actual.values[:nrev]]),
                color=RED, lw=3, marker="o", ms=6, label="actual (revealed after)")
    else:
        ax.plot([], [], color=RED, lw=3, marker="o", label="actual (revealed after)")
    ax.axvline(o, color=FG, lw=1.2, ls=":", alpha=0.8)
    ax.text(o, ymax * 0.97, " now", color=FG, fontsize=16, va="top")
    ax.axvspan(o, o + pd.Timedelta(hours=6), color=FG, alpha=0.04)
    ax.set_xlim(x0, x1)
    ax.set_ylim(0, ymax)
    ax.set_ylabel("failed attempts / hour", fontsize=17)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d\n%H:%M"))
    ax.xaxis.set_major_locator(mdates.HourLocator(byhour=[0, 12]))
    leg = ax.legend(loc="upper left", fontsize=15, frameon=True, facecolor=PANEL, edgecolor=GRID)
    for tx in leg.get_texts():
        tx.set_color(FG)

    # readout panel
    med, hi, act = f["median"].sum(), f.q90.sum(), f.actual.sum()
    pers = float(s.loc[o]) * 6
    level = "act" if med >= thr else "watch" if hi >= thr else "ok"
    box(fig, 0.71, 0.18, 0.25, 0.61)
    text(fig, 0.73, 0.75, f"Origin  {o:%b %d, %H:%M} UTC", size=20, color=MUTED)
    text(fig, 0.73, 0.69, "Next 6 h, forecast", size=20, color=MUTED, alpha=a_fc)
    text(fig, 0.73, 0.635, f"median  {fmt_int(med)}", size=30, weight="bold", color=ORANGE, alpha=a_fc)
    text(fig, 0.73, 0.585, f"q90      {fmt_int(hi)}", size=22, color=ORANGE, alpha=a_fc)
    box(fig, 0.73, 0.475, 0.10, 0.06, color=LEVEL_COLOR[level], edge=LEVEL_COLOR[level], alpha=a_fc, r=0.02)
    text(fig, 0.78, 0.505, level.upper(), size=22, weight="bold", ha="center", color=BG, alpha=a_fc)
    text(fig, 0.845, 0.505, f"threshold {fmt_int(thr)}", size=16, color=MUTED, alpha=a_fc)
    a_act = 1.0 if nrev == len(ts) else 0.0
    text(fig, 0.73, 0.41, "Next 6 h, actual", size=20, color=MUTED, alpha=a_act)
    text(fig, 0.73, 0.355, f"{fmt_int(act)}", size=30, weight="bold", color=RED, alpha=a_act)
    text(fig, 0.73, 0.29, f"Persistence (last hour × 6): {fmt_int(pers)}", size=17, color=MUTED, alpha=a_fc)
    running = s.loc[o - pd.Timedelta(hours=5):o].sum() > 0
    if not running:
        verdict, vc = "not started yet: out of scope", MUTED
    elif act >= thr:
        verdict, vc = ("escalation caught (act)", GREEN) if med >= thr else \
            ("flagged early (watch)", WATCH) if hi >= thr else ("missed", RED)
    else:
        verdict, vc = ("false alarm", RED) if med >= thr else ("quiet, no alert", MUTED)
    text(fig, 0.73, 0.225, verdict, size=22, weight="bold", alpha=a_act, color=vc)
    if t >= 1.0 + sweep:
        text(fig, 0.06, 0.05, "A real escalation in data the model never saw: flagged before it happened.",
             size=24, color=FG, alpha=fade(t, 1.0 + sweep + 0.3))


def fewer_alarms(a, b):
    """Share of false-alarm episodes avoided by rule a compared with rule b."""
    return 1 - a["false_alarms"] / b["false_alarms"] if b["false_alarms"] else 0


def s_score(fig, t, dur, d):
    b, k = d["bt"], d["camp"]
    n = k["total"]
    rows = [("Timestral median  (act)", k["median"], True),
            ("Timestral q90  (watch)", k["q90"], False),
            ("Persistence: last hour × 6  (baseline)", k["pers"], False)]
    fewer = fewer_alarms(k["median"], k["pers"])
    title(fig, t, "Backtest scoreboard, per campaign",
          f"{n} escalating campaigns · {b['networks']} networks × {b['origins']} hourly origins · "
          f"held-out last {b['held_out_hours'] // 24} days · threshold {b['threshold']:.0f} attempts in "
          f"{b['horizon']} h")
    top, hgt = 0.24, 0.50
    fa_max = max(r[1]["false_alarms"] for r in rows) * 1.45
    a_head = fade(t, 0.5)
    text(fig, 0.33, top + hgt + 0.035, f"Campaigns caught (of {n})", size=22, color=GREEN, alpha=a_head)
    text(fig, 0.65, top + hgt + 0.035, "False-alarm episodes (on-call pages)", size=22, color=RED, alpha=a_head)
    ax_c = fig.add_axes([0.33, top, 0.27, hgt])
    ax_f = fig.add_axes([0.65, top, 0.31, hgt])
    for ax, xmax in ((ax_c, n * 1.75), (ax_f, fa_max)):
        ax.set_facecolor(BG)
        for sp in ax.spines.values():
            sp.set_visible(False)
        ax.set_xticks([])
        ax.set_yticks([])
        ax.set_xlim(0, xmax)
        ax.set_ylim(-0.5, len(rows) - 0.5)
        ax.invert_yaxis()
    for i, (name, r, hl) in enumerate(rows):
        g = ease((t - 0.8 - i * 0.5) / 2.2)
        # full track of n campaigns: the grey remainder is the campaigns this rule missed
        ax_c.barh(i, n, height=0.46, color=PANEL, edgecolor=GRID, alpha=min(1, g * 3))
        ax_c.barh(i, r["caught"] * g, height=0.46, color=GREEN)
        ax_f.barh(i, r["false_alarms"] * g, height=0.46, color=RED)
        if g > 0:
            ax_c.text(n + n * 0.04, i - 0.08, f"{int(round(r['caught'] * g))} / {n}", va="center",
                      fontsize=24, color=FG, weight="bold" if hl else "normal")
            ax_c.text(n + n * 0.04, i + 0.24, f"{r['on_time']} at first hour", va="center", fontsize=15,
                      color=MUTED, alpha=g)
            ax_f.text(r["false_alarms"] * g + fa_max * 0.015, i, f"{int(round(r['false_alarms'] * g))}",
                      va="center", fontsize=24, color=FG, weight="bold" if hl else "normal")
        y = top + hgt - (i + 0.5) * hgt / len(rows)
        text(fig, 0.31, y, name, size=22, ha="right", weight="bold" if hl else "normal",
             color=FG if hl else MUTED, alpha=fade(t, 0.5 + i * 0.5))
    a = fade(t, 5.0, 0.8)
    text(fig, 0.5, 0.135, f"Nearly the same campaigns caught, {fewer:.0%} fewer false alarms",
         size=40, weight="bold", ha="center", color=ORANGE, alpha=a)
    missed = k["pers"]["caught"] - k["median"]["caught"]
    if missed > 0:
        cost = (f"act misses {missed} more campaign{'s' if missed > 1 else ''} than persistence "
                f"({k['median']['caught']} vs {k['pers']['caught']} of {n})")
    else:
        cost = f"act catches {k['median']['caught']} of {n}, persistence {k['pers']['caught']}"
    early = "as early as" if k["q90"]["on_time"] >= k["pers"]["on_time"] else "nearly as early as"
    watch = (f"watch: {early} persistence ({k['q90']['on_time']} vs {k['pers']['on_time']} at first hour), "
             f"{fewer_alarms(k['q90'], k['pers']):.0%} fewer false alarms")
    text(fig, 0.5, 0.075, f"{cost}  ·  {watch}", size=20, ha="center", color=FG, alpha=fade(t, 6.0))
    text(fig, 0.5, 0.03, f"Counted per campaign: the {k['windows']} overlapping at-risk 6 h windows merge into "
         f"{n} campaigns; consecutive false alarms count as one page.", size=16, ha="center", color=MUTED,
         alpha=fade(t, 6.5))


def risk_rows(d, n=10):
    r = d["risk"]
    order = {"act": 0, "watch": 1, "ok": 2}
    r = r.assign(o=r.level.map(order)).sort_values(["o", "next_6h_q90"], ascending=[True, False])
    return r.head(n)


def s_risk(fig, t, dur, d):
    r = d["risk"]
    cnt = r.level.value_counts()
    o = r.origin.max()
    title(fig, t, "Risk board, now",
          f"Live forecast from the last hour of the log ({o:%b %d %Y, %H:%M} UTC) · table ssh_risk · what the agents read")
    cols = [("Level", 0.05, "left"), ("Network", 0.15, "left"), ("Last 6 h", 0.40, "right"),
            ("Next 6 h median", 0.54, "right"), ("Next 6 h q90", 0.655, "right"), ("IPs*", 0.725, "right"),
            ("Invalid users*", 0.835, "right"), ("Accepted logins*", 0.96, "right")]
    y0, dy = 0.76, 0.058
    for name, x, ha in cols:
        text(fig, x, y0, name, size=18, color=MUTED, ha=ha, alpha=fade(t, 0.5))
    fig.add_artist(Rectangle((0.05, y0 - 0.027), 0.91, 0.002, transform=fig.transFigure, color=GRID))
    for i, (_, row) in enumerate(risk_rows(d).iterrows()):
        a = fade(t, 1.0 + i * 0.25)
        y = y0 - (i + 1) * dy
        c = LEVEL_COLOR[row.level]
        if i % 2 == 0:
            box(fig, 0.045, y - dy / 2 + 0.004, 0.92, dy - 0.008, color=PANEL, edge=PANEL, alpha=a, r=0.005)
        box(fig, 0.05, y - 0.018, 0.07, 0.036, color=c, edge=c, alpha=a, r=0.01)
        text(fig, 0.085, y, row.level.upper(), size=17, weight="bold", ha="center", color=BG, alpha=a)
        vals = [row.network, fmt_int(row.last_6h), fmt_int(row.next_6h_median), fmt_int(row.next_6h_q90),
                fmt_int(row.ips), fmt_int(row.invalid_users), fmt_int(row.accepted_logins)]
        for (name, x, ha), v in zip(cols[1:], vals):
            text(fig, x, y, v, size=20, ha=ha, alpha=a, color=FG,
                 weight="bold" if name == "Next 6 h median" and row.level == "act" else "normal")
    summary = f"{cnt.get('act', 0)} act (rate limit / block)  ·  {cnt.get('watch', 0)} watch (monitor)  ·  " \
              f"{cnt.get('ok', 0)} ok"
    text(fig, 0.05, 0.07, summary, size=24, alpha=fade(t, 4.0))
    text(fig, 0.96, 0.125, "* totals over the 4 weeks", size=15, color=MUTED, ha="right", alpha=fade(t, 3.0))
    if not cnt.get("act", 0):
        w = cnt.get("watch", 0)
        text(fig, 0.96, 0.07, f"The log ends on a quiet hour: nothing to block, {w} network{'s' if w != 1 else ''} "
             "to monitor." if w else "The log ends on a quiet hour: nothing to block right now.",
             size=20, color=MUTED, ha="right", alpha=fade(t, 4.5))


def s_agent(fig, t, dur, d):
    thr = float(d["bt"]["threshold"])
    net, o = d["ex_network"], d["ex_origin"]
    f = d["ex_fc"][d["ex_fc"].origin == o]
    med, hi = f["median"].sum(), f.q90.sum()
    level = "act" if med >= thr else "watch" if hi >= thr else "ok"
    action = {"act": "Rate-limit", "watch": "Monitor", "ok": "Monitor"}[level]
    ips, invalid, users = d["ex_evidence"]
    last6 = d["m"][net].loc[o - pd.Timedelta(hours=5):o].sum()
    title(fig, t, "Agent proposes, human decides",
          f"Mistral agents read the forecast and propose a response from a closed list · "
          f"case: the replay above, {o:%b %d %H:%M} UTC")
    text(fig, 0.95, 0.92, "ILLUSTRATIVE MOCK-UP · agent layer in progress", size=18, color=WATCH, ha="right",
         weight="bold", alpha=fade(t, 0.3))
    a = fade(t, 0.8, 0.7)
    box(fig, 0.15, 0.2, 0.7, 0.58, edge=LEVEL_COLOR[level], lw=2.5, alpha=a)
    text(fig, 0.18, 0.73, "PROPOSED RESPONSE", size=17, color=MUTED, weight="bold", alpha=a)
    text(fig, 0.18, 0.665, f"{action} {net} for 6 h", size=40, weight="bold", alpha=a)
    tried = ", ".join(users[:4]) if users else "n/a"
    lines = [("Why", f"Forecast next 6 h: median {fmt_int(med)}, q90 {fmt_int(hi)} failed attempts "
                     f"(threshold {fmt_int(thr)}) · level {level.upper()}"),
             ("Evidence", f"{fmt_int(last6)} failed attempts in the last 6 h · {fmt_int(ips)} IP{'s' if ips != 1 else ''} · "
                          f"users tried: {tried}"),
             ("Cost", f"{fmt_int(d['ex_accepted'])} accepted logins from this network in 4 weeks: " +
                      ("no legitimate login seen" if not d["ex_accepted"] else "may block legitimate logins")),
             ("Risk", "Low: reversible, expires after 6 h · action from the closed list")]
    for i, (k, v) in enumerate(lines):
        aa = fade(t, 1.6 + i * 0.5)
        y = 0.575 - i * 0.065
        text(fig, 0.18, y, k, size=19, color=MUTED, weight="bold", alpha=aa)
        text(fig, 0.27, y, v, size=19, alpha=aa)
    approved = t >= 7.5
    pulse = 0.5 + 0.5 * np.sin(t * 6) if 5.5 <= t < 7.5 else 0
    ab = fade(t, 4.0)
    box(fig, 0.18, 0.245, 0.16, 0.07, color=GREEN, edge=FG if pulse > 0.5 else GREEN, lw=3, alpha=ab, r=0.012)
    text(fig, 0.26, 0.28, "Approve", size=24, weight="bold", ha="center", color=BG, alpha=ab)
    box(fig, 0.36, 0.245, 0.16, 0.07, color=PANEL, edge=MUTED, alpha=ab * (0.35 if approved else 1), r=0.012)
    text(fig, 0.44, 0.28, "Reject", size=24, ha="center", color=MUTED, alpha=ab * (0.35 if approved else 1))
    if approved:
        aa = fade(t, 7.5)
        text(fig, 0.5, 0.12, "✓  Approved by on-call  ·  decision traced in Langfuse", size=30, weight="bold",
             ha="center", color=GREEN, alpha=aa)
        text(fig, 0.5, 0.065, "Every proposal, tool call and human decision is logged for audit.", size=20,
             ha="center", color=MUTED, alpha=fade(t, 8.3))


def s_close(fig, t, dur, d):
    k = d["camp"]
    fewer = fewer_alarms(k["median"], k["pers"])
    text(fig, 0.5, 0.62, "Forecast the escalation. Propose a response. A human decides.", size=40, weight="bold",
         ha="center", alpha=fade(t, 0.3))
    text(fig, 0.5, 0.50, f"{k['median']['caught']} of {k['total']} campaigns flagged, "
         f"{fewer:.0%} fewer false alarms than persistence", size=28, color=ORANGE, ha="center", alpha=fade(t, 1.2))
    text(fig, 0.5, 0.34, "Real SSH logs (Loghub)  ·  ClickHouse  ·  Mistral Timestral  ·  Mistral agents  ·  Langfuse",
         size=22, color=MUTED, ha="center", alpha=fade(t, 2.0))


SCENES = [(s_title, 6), (s_data, 12), (s_replay, 22), (s_score, 11), (s_risk, 10), (s_agent, 12), (s_close, 6)]


def render(d, out, fps=30):
    import imageio_ffmpeg

    fig = plt.figure(figsize=(W / DPI, H / DPI), dpi=DPI)
    writer = imageio_ffmpeg.write_frames(str(out), (W, H), fps=fps, codec="libx264", pix_fmt_in="rgb24",
                                         pix_fmt_out="yuv420p", quality=None, macro_block_size=8,
                                         output_params=["-crf", "18", "-preset", "medium", "-movflags", "+faststart"])
    writer.send(None)
    total = sum(s[1] for s in SCENES)
    n = 0
    for fn, dur in SCENES:
        for i in range(int(dur * fps)):
            t = i / fps
            fig.clf()
            fig.patches.clear()
            fn(fig, t, dur, d)
            # fade from and to black at scene edges
            edge = min(t / 0.4, (dur - t) / 0.4, 1.0)
            if edge < 1:
                fig.add_artist(Rectangle((0, 0), 1, 1, transform=fig.transFigure, color=BG, alpha=1 - max(edge, 0),
                                         zorder=100))
            fig.canvas.draw()
            writer.send(np.ascontiguousarray(np.asarray(fig.canvas.buffer_rgba())[:, :, :3]))
            n += 1
        print(f"  {fn.__name__:9} done ({n / fps:.0f} / {total} s)", flush=True)
    writer.close()
    plt.close(fig)


def preview(d, folder, times):
    """PNG stills at given global times (seconds), without encoding the video."""
    fig = plt.figure(figsize=(W / DPI, H / DPI), dpi=DPI)
    for g in times:
        start = 0.0
        for fn, dur in SCENES:
            if g < start + dur:
                fig.clf()
                fig.patches.clear()
                fn(fig, g - start, dur, d)
                fig.savefig(pathlib.Path(folder) / f"preview_{g:05.1f}s.png", dpi=DPI)
                break
            start += dur
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="soc_demo.mp4")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--run", default=None, help="backtest run_id (default: the latest)")
    ap.add_argument("--network", default=None, help="backtest example network, with --origin")
    ap.add_argument("--origin", default=None, help='backtest example origin, e.g. "2018-01-03 14:00:00"')
    ap.add_argument("--preview", default=None, help="comma-separated times in seconds: write PNG stills instead")
    a = ap.parse_args()
    d = load(data.client(), a.network, a.origin, a.run)
    b, k = d["bt"], d["camp"]
    print(f"run {b['run_id']} | {k['windows']} at-risk windows = {k['total']} campaigns | "
          + " | ".join(f"{r} {k[r]['caught']}/{k['total']} caught, {k[r]['on_time']} first hour, "
                       f"{k[r]['false_alarms']} false-alarm episodes" for r in ("median", "q90", "pers")))
    print(f"example: {d['ex_network']} at {d['ex_origin']} | risk levels: {d['risk'].level.value_counts().to_dict()}")
    out = pathlib.Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if a.preview:
        return preview(d, out.parent, [float(x) for x in a.preview.split(",")])
    render(d, out, a.fps)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
