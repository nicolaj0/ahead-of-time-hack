"""Demo video v3 for the pitch: the team's on-call story, fact-checked, with narration (offline Windows TTS) and
burned-in subtitles. Scenes that show a real screen (Langfuse, the console) are placeholder cards: cut the real
recordings in at the times printed by the script (and listed in the .srt).

Usage (repo root, CLICKHOUSE_* env vars set, read-only):
    python scripts/demo_video_v3.py --out video/soc_demo_v3.mp4 [--voice "Microsoft Zira Desktop"] [--no-audio]
    python scripts/demo_video_v3.py --out video/x.mp4 --preview 3,20,40   # PNG stills, no encoding
    python scripts/demo_video_v3.py --out video/x.mp4 --screens <dir> [--screens-map scripts/demo_video_v3_screens.json]
        # real screen captures (PNG/JPG in <dir>) replace the placeholder cards, with a slow pan/zoom and crossfades;
        # the map may also rewrite narration lines so they match the captured trace

Writes next to the MP4: <name>.srt (subtitles), <name>_narration.txt (narration and cut points), <name>.wav.
Reuses the style and helpers of demo_video.py (v2), which it does not modify.
"""
import argparse
import pathlib
import subprocess
import sys
import tempfile
import wave

import numpy as np
import pandas as pd

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import demo_video as v2  # noqa: E402  (style, rcParams, drawing helpers)
from demo_video import (BG, BLUE, FG, GREEN, GRID, MUTED, ORANGE, PANEL, RED, WATCH, box, ease, fade,  # noqa: E402
                        fmt_int, style_axes, text)

import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyBboxPatch, Rectangle  # noqa: E402

from hack import data  # noqa: E402
from soc import campaigns  # noqa: E402

W, H, DPI = v2.W, v2.H, v2.DPI
EXAMPLE = ("183.192.189.0/24", "2018-01-03 03:00:00")  # a 3 a.m. window of the held-out week: act, high case far above
PAD = 0.6  # seconds of silence before the narration of each scene
TAIL = 0.9  # and after
SUB_Y = 0.045

# ---------------------------------------------------------------- narration (fact-checked wording)

NARRATION = [
    ("oncall", "It is three in the morning. Julien is the analyst on call. Every false alarm costs him a page, a "
               "triage, and lost sleep. So his phone should only ring when it matters. Tonight, it rings. One network "
               "is likely to flood his server with failed logins."),
    ("trace", "Before paging him, a team of agents did the work. Here they are, in Langfuse. One pulled the last day "
              "of activity. One read the forecast. One proposed a response. One challenged it. One wrote the ticket."),
    ("critic", "Open the critic's step. The first agent proposed to block the network. The critic checked the "
               "forecast range and the accepted logins first. It can keep the action or lower it, never raise it. "
               "Here, it kept the block. These logs are written by attackers. So the agents never read a log line, "
               "only counts, and they can only choose from a fixed list of three actions."),
    ("data", "Where does this come from? Six hundred fifty five thousand raw log lines, in ClickHouse. SQL parses "
             "them, and one query turns them into hourly series, for the top one hundred forty seven networks. "
             "Every forecast and every decision is stored here too."),
    ("forecast", "What happens next? Timestral forecasts the next six hours for each of these networks. For this "
                 "one, the expected case is already above the alert line. The high case is far above. In our test "
                 "week, about nine times out of ten, reality stayed below the high case."),
    ("choices", "Julien sees three choices. Monitor: if we are wrong, the wave arrives before anyone acts. Rate "
                "limit: it slows the attack, and cuts nobody off, but slows every user on that network. Block: it "
                "stops the attack, but cuts every user on that network. At the expected case, a rate limit could be "
                "enough. At the high case, only a block holds."),
    ("approve", "The agents recommend the block. Julien decides. He approves. The agents executed nothing: his click "
                "records the decision. If the network is still at risk six hours later, the agents review it again, "
                "and a human decides again."),
    ("audit", "Back in Langfuse, the same run now carries Julien's approval. His manager can audit everything. Each "
              "agent, each model call, and the data it read. How long it took. What it cost. And scores: did the "
              "critic lower the action, did the analyst approve, and, once we know what followed, was the action "
              "right?"),
    ("backtest", "Why should Julien trust this page? We tested it on a week the model never saw: two hundred and seven "
                 "at-risk windows. The simple rule raised one hundred and seven false alarms. Ours raised sixteen. "
                 "The simple rule catches eight more windows. One lab server, one test week."),
    ("close", "The building blocks were prepared before today. The SOC agent was built today. Fewer false alarms. "
              "Julien goes back to sleep. And a human approves every action."),
]
PLACEHOLDERS = {"trace": "Langfuse trace tree", "critic": "Langfuse, critic step",
                "approve": "SOC console, approve", "audit": "Langfuse, same trace after approval"}


# ---------------------------------------------------------------- data (read-only)

def load(c):
    q = lambda sql, **p: c.query(sql, parameters=p or None).result_rows
    d = {}
    bt = c.query_df("SELECT * FROM ssh_backtests ORDER BY created DESC LIMIT 1").iloc[0].to_dict()
    d["bt"], run, thr = bt, bt["run_id"], float(bt["threshold"])
    d["raw_lines"] = q("SELECT count() FROM ssh_raw")[0][0]
    d["events"] = q("SELECT count() FROM ssh_events")[0][0]
    d["all_networks"] = q("SELECT count() FROM ssh_networks")[0][0]
    hourly = c.query_df("SELECT network, ts, failed FROM ssh_hourly ORDER BY ts")
    m = hourly.pivot(index="ts", columns="network", values="failed").astype(float).fillna(0)
    m.index = pd.DatetimeIndex(m.index).tz_localize(None)
    d["m"] = m.asfreq("h", fill_value=0)
    d["top"] = list(d["m"].sum().sort_values(ascending=False).index[:4])
    net, origin = EXAMPLE
    d["net"], d["origin"] = net, pd.Timestamp(origin)
    fc = c.query_df("""SELECT step, q10, median, q90, actual FROM ssh_forecasts
                       WHERE run_id = %(r)s AND network = %(n)s AND origin = %(o)s ORDER BY step""",
                    parameters={"r": run, "n": net, "o": origin})
    if fc.empty:
        raise SystemExit(f"no forecast for {net} at {origin} in run {run}")
    d["fc"] = fc
    d["accepted"] = q("SELECT accepted FROM ssh_networks WHERE network = %(n)s", n=net)[0][0]
    o = d["origin"]
    d["ips24"] = q("""SELECT uniqExact(ip) FROM ssh_events WHERE network = %(n)s AND ts >= %(a)s AND ts < %(b)s""",
                   n=net, a=(o - pd.Timedelta(hours=23)).to_pydatetime(), b=(o + pd.Timedelta(hours=1)).to_pydatetime())[0][0]
    # coverage of the high case (q90) on 6 h totals, held-out week, campaign already running
    d["cov"] = q("""SELECT count(), countIf(a <= h) FROM (
        SELECT x.a, x.h, w.last6 FROM (
            SELECT network, origin, sum(actual) a, sum(q90) h FROM ssh_forecasts
            WHERE run_id = %(r)s AND kind = 'backtest' GROUP BY network, origin HAVING countIf(actual IS NULL) = 0) x
        INNER JOIN (SELECT network, ts, sum(failed) OVER (PARTITION BY network ORDER BY ts
                    ROWS BETWEEN 5 PRECEDING AND CURRENT ROW) last6 FROM ssh_hourly) w
            ON w.network = x.network AND w.ts = x.origin) WHERE last6 > 0""", r=run)[0]
    _, _, total, windows, per_rule = campaigns.run(run, c)
    d["camp"] = dict(total=total, windows=windows, median=per_rule["median (act)"], pers=per_rule["persistence"])
    return d


# ---------------------------------------------------------------- helpers

def head(fig, t, s, sub=None):
    text(fig, 0.05, 0.92, s, size=40, weight="bold", alpha=fade(t, 0.1))
    if sub:
        text(fig, 0.05, 0.865, sub, size=22, color=MUTED, alpha=fade(t, 0.4))


def dashed(fig, x, y, w, h, color, alpha=1.0):
    fig.patches.append(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=0.012",
                                      transform=fig.transFigure, facecolor=PANEL, edgecolor=color, linewidth=2.5,
                                      linestyle=(0, (6, 4)), alpha=alpha, figure=fig))


def placeholder(fig, t, label, lines, note):
    """Card for a real screen recording: the team cuts the recording in over it."""
    a = fade(t, 0.2)
    dashed(fig, 0.08, 0.17, 0.84, 0.72, WATCH, alpha=a)
    text(fig, 0.5, 0.82, f"[SCREEN RECORDING: {label}]", size=40, weight="bold", ha="center", color=WATCH, alpha=a)
    text(fig, 0.5, 0.765, "placeholder: cut in a 10 to 20 s recording of the real screen here", size=20,
         color=MUTED, ha="center", alpha=a)
    for i, (k, v) in enumerate(lines):
        aa = fade(t, 0.6 + i * 0.35)
        y = 0.67 - i * 0.068
        text(fig, 0.13, y, k, size=22, weight="bold", color=FG, alpha=aa)
        text(fig, 0.40, y, v, size=22, color=FG, alpha=aa)
    if note:
        text(fig, 0.5, 0.215, note, size=18, color=MUTED, ha="center", alpha=fade(t, 1.5))


# ---------------------------------------------------------------- scenes (fig, t, dur, d)

def s_oncall(fig, t, dur, d):
    fc, thr = d["fc"], float(d["bt"]["threshold"])
    text(fig, 0.5, 0.74, f"{d['origin']:%H:%M}", size=150, weight="bold", ha="center", alpha=fade(t, 0.2))
    text(fig, 0.5, 0.60, "Analyst on call: Julien", size=34, color=MUTED, ha="center", alpha=fade(t, 0.8))
    text(fig, 0.5, 0.52, "Every false alarm: a page, a triage, lost sleep", size=28, color=MUTED, ha="center",
         alpha=fade(t, 2.0))
    ring = t >= dur * 0.55
    if ring:
        a = fade(t, dur * 0.55)
        pulse = 0.5 + 0.5 * np.sin(t * 9)
        box(fig, 0.12, 0.24, 0.76, 0.17, edge=RED, lw=2 + 2 * pulse, alpha=a)
        text(fig, 0.15, 0.355, "PAGE  ·  P2  ·  ACT", size=22, weight="bold", color=RED, alpha=a)
        text(fig, 0.15, 0.295, f"{d['net']}: expected {fmt_int(fc['median'].sum())} failed logins in the next 6 h "
             f"(alert line {fmt_int(thr)})", size=24, alpha=a)
    text(fig, 0.5, 0.15, "SOC on-call agent  ·  Mistral Timestral  ·  ClickHouse  ·  Mistral agents  ·  Langfuse",
         size=18, color=MUTED, ha="center", alpha=fade(t, 0.5))


def s_trace(fig, t, dur, d):
    placeholder(fig, t, "Langfuse trace tree", [
        ("incident", "one trace per network and hour, tags net / action / priority"),
        ("  orchestrator", "proposes ONE action, function calling over two tools"),
        ("    data-agent", "last 24 h of activity, counts only"),
        ("    forecast-agent", "Timestral forecast as stored in ClickHouse"),
        ("  critic", "may keep or lower the action, never raise it"),
        ("  drafter", "writes the ticket: headline and risk"),
    ], "each mistral call is a generation with tokens and cost")


def s_critic(fig, t, dur, d):
    fc = d["fc"]
    placeholder(fig, t, "Langfuse, critic step", [
        ("Proposed", "BLOCK"),
        ("Critic", "checks the range and accepted logins; keep or lower only"),
        ("Forecast", f"next 6 h: expected {fmt_int(fc['median'].sum())}, high case {fmt_int(fc.q90.sum())}"),
        ("Accepted logins", f"{fmt_int(d['accepted'])} from this network (block allowed)"),
        ("Agents read", "counts and the forecast: no log line, no username, no IP"),
        ("Closed list", "monitor < rate limit < block"),
    ], "guardrails in code: no block with accepted logins; a possible compromise is never left at monitor")


def s_data(fig, t, dur, d):
    m = d["m"]
    head(fig, t, "ClickHouse: from raw logs to hourly series",
         f"Real SSH logs of one server · {m.index[0]:%b %d %Y} to {m.index[-1]:%b %d %Y} (UTC) · failed logins per hour")
    steps = [(fmt_int(d["raw_lines"]), "raw log lines (ssh_raw)"),
             (fmt_int(d["events"]), "events parsed in SQL (ssh_events)"),
             (f"{m.shape[1]} networks", f"top /24 of {fmt_int(d['all_networks'])} · hourly series (ssh_hourly)")]
    for i, (big, small) in enumerate(steps):
        a = fade(t, 0.8 + i * 1.0)
        y = 0.66 - i * 0.20
        box(fig, 0.05, y - 0.07, 0.29, 0.14, alpha=a, edge=BLUE if i == 2 else GRID)
        text(fig, 0.07, y + 0.022, big, size=34, weight="bold", alpha=a, color=BLUE if i == 2 else FG)
        text(fig, 0.07, y - 0.035, small, size=17, color=MUTED, alpha=a)
        if i < 2:
            text(fig, 0.195, y - 0.10, "↓", size=28, color=MUTED, alpha=fade(t, 1.3 + i * 1.0), ha="center")
    reveal = ease((t - 1.5) / max(dur - 4.0, 1))
    n = max(2, int(len(m) * reveal))
    for i, net in enumerate(d["top"]):
        ax = fig.add_axes([0.40, 0.68 - i * 0.155, 0.56, 0.12])
        s = m[net]
        ax.fill_between(s.index[:n], s.values[:n], color=BLUE, alpha=0.35, lw=0)
        ax.plot(s.index[:n], s.values[:n], color=BLUE, lw=1.4)
        ax.set_xlim(m.index[0], m.index[-1])
        ax.set_ylim(0, s.max() * 1.1)
        style_axes(ax)
        ax.yaxis.set_major_locator(plt.MaxNLocator(3))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d"))
        if i < len(d["top"]) - 1:
            ax.set_xticklabels([])
        ax.text(0.01, 0.88, f"{net}  ·  {fmt_int(s.sum())} failed", transform=ax.transAxes, fontsize=16,
                color=FG, va="top")
    text(fig, 0.05, 0.12, "Forecasts (ssh_forecasts) and analyst decisions (soc_decisions) are stored here too.",
         size=20, color=MUTED, alpha=fade(t, dur - 5))


def s_forecast(fig, t, dur, d):
    thr = float(d["bt"]["threshold"])
    fc, o, net = d["fc"], d["origin"], d["net"]
    s = d["m"][net]
    x0 = o - pd.Timedelta(hours=30)
    hist = s.loc[x0:o]
    ts = o + pd.to_timedelta(fc.step.values, unit="h")
    med, hi = fc["median"].sum(), fc.q90.sum()
    head(fig, t, "Timestral: the next 6 hours",
         f"Network {net} · {o:%b %d, %H:%M} UTC · held-out week, the model never saw it")
    ax = fig.add_axes([0.06, 0.20, 0.52, 0.58])
    style_axes(ax)
    ax.plot(hist.index, hist.values, color=BLUE, lw=2.6, label="failed logins / hour (history)")
    ax.fill_between(hist.index, hist.values, color=BLUE, alpha=0.15, lw=0)
    a = ease((t - 1.0) / 1.0)
    xs = np.concatenate([[o], ts])
    last = float(s.loc[o])
    ax.fill_between(xs, np.concatenate([[last], fc.q10.values]), np.concatenate([[last], fc.q90.values]),
                    color=ORANGE, alpha=0.22 * a, lw=0, label="range up to the high case (q90)")
    ax.plot(xs, np.concatenate([[last], fc["median"].values]), color=ORANGE, lw=3, ls="--", alpha=a,
            label="expected case (median)")
    ax.axvline(o, color=FG, lw=1.2, ls=":", alpha=0.8)
    ymax = max(hist.max(), fc.q90.max()) * 1.25
    ax.text(o, ymax * 0.97, " now", color=FG, fontsize=16, va="top")
    ax.set_xlim(x0, o + pd.Timedelta(hours=7))
    ax.set_ylim(0, ymax)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d\n%H:%M"))
    ax.xaxis.set_major_locator(mdates.HourLocator(byhour=[0, 6, 12, 18]))
    leg = ax.legend(loc="upper left", fontsize=15, frameon=True, facecolor=PANEL, edgecolor=GRID)
    for tx in leg.get_texts():
        tx.set_color(FG)
    # 6 h totals against the alert line
    text(fig, 0.63, 0.77, "Total over the next 6 h", size=24, weight="bold", alpha=fade(t, 1.5))
    bx = fig.add_axes([0.63, 0.36, 0.33, 0.36])
    bx.set_facecolor(BG)
    for sp in bx.spines.values():
        sp.set_visible(False)
    bx.set_yticks([])
    bx.set_xticks([])
    rows = [("expected case", med, ORANGE, 2.0), ("high case", hi, ORANGE, 4.0)]
    xmax = hi * 1.35
    bx.set_xlim(0, xmax)
    bx.set_ylim(-0.6, 1.6)
    bx.invert_yaxis()
    for i, (name, v, col, start) in enumerate(rows):
        g = ease((t - start) / 1.5)
        bx.barh(i, v * g, height=0.5, color=col, alpha=0.95 if i == 0 else 0.55)
        if g > 0:
            bx.text(v * g + xmax * 0.015, i, fmt_int(v * g), va="center", fontsize=26, color=FG, weight="bold")
            bx.text(thr + xmax * 0.012, i - 0.42, name, va="center", fontsize=19, color=MUTED)
    al = fade(t, 1.5)
    bx.axvline(thr, color=RED, lw=3, alpha=al)
    bx.text(thr + xmax * 0.012, 1.5, f"alert line {fmt_int(thr)}", color=RED, fontsize=18, va="center", alpha=al)
    n, below = d["cov"]
    text(fig, 0.63, 0.29, f"Test week, campaigns already running: the actual 6 h total", size=18, color=MUTED,
         alpha=fade(t, dur - 7))
    text(fig, 0.63, 0.25, f"stayed below the high case in {below / n:.0%} of windows ({fmt_int(below)} / {fmt_int(n)})",
         size=18, color=FG, alpha=fade(t, dur - 7))


def s_choices(fig, t, dur, d):
    fc = d["fc"]
    head(fig, t, "Three choices, three trade-offs",
         f"Closed list of actions · expected {fmt_int(fc['median'].sum())} · high case {fmt_int(fc.q90.sum())} "
         "failed logins in 6 h")
    cards = [("MONITOR", "No rule, keep watching", "If we are wrong, the wave arrives\nbefore anyone acts", MUTED,
              "cost ~0"),
             ("RATE LIMIT", "~10 new SSH connections / hour\nfor the whole /24", "Slows the attack, cuts nobody off,\n"
              "slows every user on that network", WATCH, "enough at the expected case"),
             ("BLOCK", "Drop SSH from the /24", "Stops the attack, cuts every user\non that network", RED,
              "holds at the high case")]
    for i, (name, what, trade, col, fit) in enumerate(cards):
        a = fade(t, 0.8 + i * 2.6)
        x = 0.05 + i * 0.31
        box(fig, x, 0.22, 0.28, 0.56, edge=col, lw=2.5, alpha=a)
        text(fig, x + 0.02, 0.72, name, size=34, weight="bold", color=col, alpha=a)
        text(fig, x + 0.02, 0.62, what, size=20, color=MUTED, alpha=a, va="center", linespacing=1.4)
        text(fig, x + 0.02, 0.47, trade, size=21, color=FG, alpha=a, va="center", linespacing=1.4)
        aa = fade(t, dur * 0.72 + i * 0.4) if i else a
        box(fig, x + 0.02, 0.27, 0.24, 0.07, color=BG, edge=col, alpha=aa, r=0.01)
        text(fig, x + 0.14, 0.305, fit, size=19, ha="center", color=col, weight="bold", alpha=aa)


def s_approve(fig, t, dur, d):
    placeholder(fig, t, "SOC console, approve", [
        ("Incident", f"{d['net']} · P2 · ACT"),
        ("Proposed by the agents", "BLOCK (critic agrees)"),
        ("Rule shown", f"iptables -I INPUT -s {d['net']} -p tcp --dport 22 -j DROP"),
        ("Julien", "Approve  →  recorded in Langfuse and ClickHouse"),
        ("Executed", "nothing: the console records the decision"),
        ("Six hours later", "if still at risk, the agents open a new review"),
    ], "the same network cannot reopen an incident for 6 h (harness cooldown)")


def s_audit(fig, t, dur, d):
    placeholder(fig, t, "Langfuse, same trace after approval", [
        ("Spans", "each agent, each Mistral call, the data each one read"),
        ("Latency", "per span and for the whole incident"),
        ("Cost", "tokens and USD per call (cache hits cost 0)"),
        ("Score", "critic_downgraded: did the critic lower the action?"),
        ("Score", "human_validation: did the analyst approve?"),
        ("Score", "escalation_correct: was the action right, given what followed?"),
    ], None)


def s_backtest(fig, t, dur, d):
    b, k = d["bt"], d["camp"]
    head(fig, t, "Tested on a week the model never saw",
         f"{b['at_risk']} at-risk 6 h windows · {b['networks']} networks × {b['origins']} hourly origins · "
         f"alert line {b['threshold']:.0f} failed logins in {b['horizon']} h")
    rows = [("Simple rule\n(last hour × 6)", b["false_alarms_persistence"], b["caught_persistence"], False),
            ("Timestral\n(expected case)", b["false_alarms_median"], b["caught_median"], True)]
    fmax = max(r[1] for r in rows) * 1.3
    text(fig, 0.27, 0.76, "False alarms (pages for nothing)", size=24, color=RED, alpha=fade(t, 0.5))
    text(fig, 0.72, 0.76, f"Windows caught (of {b['at_risk']})", size=24, color=GREEN, alpha=fade(t, 0.5))
    ax_f = fig.add_axes([0.27, 0.36, 0.40, 0.36])
    ax_c = fig.add_axes([0.72, 0.36, 0.24, 0.36])
    for ax, xmax in ((ax_f, fmax), (ax_c, b["at_risk"] * 1.45)):
        ax.set_facecolor(BG)
        for sp in ax.spines.values():
            sp.set_visible(False)
        ax.set_xticks([])
        ax.set_yticks([])
        ax.set_xlim(0, xmax)
        ax.set_ylim(-0.5, 1.5)
        ax.invert_yaxis()
    for i, (name, fa, caught, hl) in enumerate(rows):
        g = ease((t - 1.0 - i * 2.0) / 1.8)
        ax_f.barh(i, fa * g, height=0.5, color=RED, alpha=1 if hl else 0.6)
        ax_c.barh(i, b["at_risk"], height=0.5, color=PANEL, edgecolor=GRID, alpha=min(1, g * 3))
        ax_c.barh(i, caught * g, height=0.5, color=GREEN, alpha=1 if hl else 0.6)
        if g > 0:
            ax_f.text(fa * g + fmax * 0.02, i, fmt_int(fa * g), va="center", fontsize=34, color=FG,
                      weight="bold" if hl else "normal")
            ax_c.text(b["at_risk"] * 1.03, i, fmt_int(caught * g), va="center", fontsize=28, color=FG,
                      weight="bold" if hl else "normal")
        y = 0.36 + 0.36 * (1 - (i + 0.5) / 2)
        text(fig, 0.25, y, name, size=24, ha="right", va="center", weight="bold" if hl else "normal",
             color=FG if hl else MUTED, alpha=fade(t, 0.5 + i * 2.0), linespacing=1.3)
    text(fig, 0.5, 0.255, f"{b['false_alarms_persistence']} false alarms vs {b['false_alarms_median']}  ·  "
         f"the simple rule catches {b['caught_persistence'] - b['caught_median']} more windows",
         size=30, weight="bold", ha="center", color=ORANGE, alpha=fade(t, dur * 0.55))
    m, p = k["median"], k["pers"]
    text(fig, 0.5, 0.195, f"Per campaign: {k['windows']} windows = {k['total']} campaigns · caught {m['caught']} vs "
         f"{p['caught']} · false-alarm episodes {m['false_alarms']} vs {p['false_alarms']}  ·  "
         "one lab server, one test week; the alert line was chosen on this week", size=16, ha="center",
         color=MUTED, alpha=fade(t, dur * 0.65))


def s_close(fig, t, dur, d):
    b = d["bt"]
    text(fig, 0.5, 0.70, "Building blocks prepared before today. The SOC agent built today.", size=28, color=MUTED,
         ha="center", alpha=fade(t, 0.3))
    text(fig, 0.5, 0.57, "Fewer false alarms. A human approves every action.", size=46, weight="bold", ha="center",
         alpha=fade(t, 1.5))
    text(fig, 0.5, 0.46, f"{b['false_alarms_median']} false alarms instead of {b['false_alarms_persistence']} "
         "on a week the model never saw", size=28, color=ORANGE, ha="center", alpha=fade(t, 2.5))
    text(fig, 0.5, 0.30, "Mistral Timestral  ·  ClickHouse  ·  Mistral agents  ·  Langfuse", size=22, color=MUTED,
         ha="center", alpha=fade(t, 3.5))



# ---------------------------------------------------------------- real screens (--screens)

SCREENS = {}  # scene key -> list of stills, filled from the map by main() when --screens is given
SCR_Y0, SCR_Y1 = 0.09, 0.925  # image band between the subtitles and the caption
XF = 0.7  # crossfade seconds between two stills
_IMG = {}


def _img(path, masks=()):
    """The capture, with optional masks (x0, y0, x1, y1) filled with the colour just left of them (mouse cursor)."""
    from PIL import Image, ImageDraw
    k = (path, tuple(map(tuple, masks)))
    if k not in _IMG:
        im = Image.open(path).convert("RGB")
        dr = ImageDraw.Draw(im)
        for x0, y0, x1, y1 in masks:
            dr.rectangle([x0, y0, x1, y1], fill=im.getpixel((max(0, x0 - 4), y0)))
        _IMG[k] = im
    return _IMG[k]


def _still_frame(st, u):
    """One still at progress u (0..1): its crop eased from 'from' to 'to', fitted in the band (no upscale past
    max_scale), on the background colour. Returns the RGB array and the mapping source px -> band px."""
    from PIL import Image
    aw, ah = W, int(round(H * (SCR_Y1 - SCR_Y0)))
    im = _img(st["path"], st.get("mask", []))
    a, b = st.get("from") or [0, 0, im.width, im.height], st.get("to") or st.get("from") or [0, 0, im.width, im.height]
    e = ease(u) if st.get("ease", True) else u
    r = [a[i] + (b[i] - a[i]) * e for i in range(4)]
    rw, rh = r[2] - r[0], r[3] - r[1]
    sc = min(aw * 0.94 / rw, ah * 0.94 / rh, st.get("max_scale", 3.0))
    w, h = max(2, int(round(rw * sc))), max(2, int(round(rh * sc)))
    tile = im.transform((w, h), Image.EXTENT, tuple(r), resample=Image.BICUBIC)
    bg = tuple(int(BG[i:i + 2], 16) for i in (1, 3, 5))
    canvas = Image.new("RGB", (aw, ah), bg)
    ox, oy = (aw - w) // 2, (ah - h) // 2
    canvas.paste(tile, (ox, oy))
    return np.asarray(canvas), (r, sc, ox, oy)


def s_screens(fig, t, dur, d, stills):
    n = len(stills)
    seg = dur / n
    i = min(int(t // seg), n - 1)
    u = (t - i * seg) / seg
    frame, (r, sc, ox, oy) = _still_frame(stills[i], u)
    tail = (i + 1) * seg - t
    if i < n - 1 and tail < XF:  # crossfade into the next still
        k = 1 - tail / XF
        nxt, _ = _still_frame(stills[i + 1], 0.0)
        frame = (frame * (1 - k) + nxt * k).astype(np.uint8)
    else:
        k = 0.0
    ax = fig.add_axes([0, SCR_Y0, 1, SCR_Y1 - SCR_Y0])
    ax.imshow(frame, interpolation="none")
    ax.set_xlim(0, frame.shape[1])
    ax.set_ylim(frame.shape[0], 0)
    ax.axis("off")
    st = stills[i]
    if st.get("box"):
        x0, y0, x1, y1 = st["box"]
        ba = fade(u * seg, seg * 0.2, 0.6) * (1 - k)
        if ba > 0:
            ax.add_patch(FancyBboxPatch((ox + (x0 - r[0]) * sc, oy + (y0 - r[1]) * sc), (x1 - x0) * sc,
                                        (y1 - y0) * sc, boxstyle="round,pad=4,rounding_size=8", fill=False,
                                        edgecolor=WATCH, linewidth=4, alpha=ba))
    cap = st.get("caption")
    if cap:
        ca = fade(u * seg, 0.15) * (1 - k) if i else fade(t, 0.2) * (1 - k)
        if i and u * seg < 0.5:  # caption of the new still fades in after the crossfade
            ca = fade(u * seg, 0.0, 0.5)
        text(fig, 0.03, 0.962, cap, size=26, weight="bold", color=FG, alpha=ca, va="center")
    if st.get("source"):
        text(fig, 0.97, 0.962, st["source"], size=18, color=MUTED, ha="right", va="center", alpha=fade(t, 0.2))


def load_screens(folder, map_path):
    import json
    m = json.loads(pathlib.Path(map_path).read_text(encoding="utf-8"))
    folder = pathlib.Path(folder)
    for key, stills in m.get("scenes", {}).items():
        for st in stills:
            st["path"] = str(folder / st["image"])
            if not pathlib.Path(st["path"]).exists():
                raise SystemExit(f"missing screen {st['path']}")
        SCREENS[key] = stills
    return m.get("narration", {})


SCENE_FN = {"oncall": s_oncall, "trace": s_trace, "critic": s_critic, "data": s_data, "forecast": s_forecast,
            "choices": s_choices, "approve": s_approve, "audit": s_audit, "backtest": s_backtest, "close": s_close}


# ---------------------------------------------------------------- narration audio and subtitles

def tts(texts, folder, voice):
    """One WAV per scene with Windows System.Speech (offline). Returns the paths, or None if it fails."""
    folder.mkdir(parents=True, exist_ok=True)
    ps = ["Add-Type -AssemblyName System.Speech", "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer",
          f"$s.SelectVoice('{voice}')", "$s.Rate = 0"]
    paths = []
    for i, tx in enumerate(texts):
        p = folder / f"n{i:02d}.wav"
        tf = folder / f"n{i:02d}.txt"
        tf.write_text(tx, encoding="utf-8")
        ps += [f"$s.SetOutputToWaveFile('{p}')", f"$s.Speak([IO.File]::ReadAllText('{tf}'))"]
        paths.append(p)
    ps.append("$s.SetOutputToNull(); $s.Dispose()")
    r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", "; ".join(ps)], capture_output=True, text=True)
    if r.returncode or not all(p.exists() for p in paths):
        print("TTS failed:", r.stderr[-500:])
        return None
    return paths


def wav_info(p):
    with wave.open(str(p)) as w:
        return w.getparams(), w.readframes(w.getnframes())


def timeline(durations):
    out, start = [], 0.0
    for dur in durations:
        out.append((start, start + dur))
        start += dur
    return out


def chunks(narr, max_chars=70):
    """Subtitle lines: sentences, split at commas or colons when too long."""
    import re
    out = []
    for sent in re.findall(r"[^.?!]+[.?!]", narr):
        sent = sent.strip()
        while len(sent) > max_chars:
            cut = max(sent.rfind(", ", 0, max_chars), sent.rfind(": ", 0, max_chars))
            cut = cut + 1 if cut > 20 else sent.rfind(" ", 0, max_chars)
            out.append(sent[:cut].strip())
            sent = sent[cut:].strip()
        out.append(sent)
    return out


def subtitle_cues(narr, start, speech):
    """(t0, t1, text) within the scene: time shared by character count over the spoken part."""
    parts = chunks(narr)
    total = sum(len(p) for p in parts)
    cues, t = [], start
    for p in parts:
        dt = speech * len(p) / total
        cues.append((t, t + dt, p))
        t += dt
    return cues


def srt_time(s):
    ms = int(round(s * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


# ---------------------------------------------------------------- render

def plan(audio_paths, narration=None, wpm=150):
    """(key, narration, duration, speech seconds) per scene."""
    out = []
    for i, (key, narr) in enumerate(narration or NARRATION):
        if audio_paths:
            prm, frames = wav_info(audio_paths[i])
            speech = prm.nframes / prm.framerate
        else:
            speech = len(narr.split()) / wpm * 60
        out.append((key, narr, PAD + speech + TAIL, speech))
    return out


def draw(fig, key, t, dur, d, cues):
    fig.clf()
    fig.patches.clear()
    if key in SCREENS:
        s_screens(fig, t, dur, d, SCREENS[key])
    else:
        SCENE_FN[key](fig, t, dur, d)
    for c0, c1, s in cues:
        if c0 <= t < c1:
            fig.add_artist(Rectangle((0, 0), 1, 0.09, transform=fig.transFigure, color="#000000", alpha=0.72,
                                     zorder=50))
            fig.text(0.5, SUB_Y, s, fontsize=30, color="#ffffff", ha="center", va="center", zorder=51)
    edge = min(t / 0.35, (dur - t) / 0.35, 1.0)
    if edge < 1:
        fig.add_artist(Rectangle((0, 0), 1, 1, transform=fig.transFigure, color=BG, alpha=1 - max(edge, 0),
                                 zorder=100))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="soc_demo_v3.mp4")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--voice", default="Microsoft Zira Desktop")
    ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--preview", default=None, help="comma-separated times in seconds: write PNG stills instead")
    ap.add_argument("--screens", default=None, help="folder of real screen captures replacing the placeholder cards")
    ap.add_argument("--screens-map", default=str(pathlib.Path(__file__).with_name("demo_video_v3_screens.json")),
                    help="JSON: scenes -> stills (image, from/to crop, box, caption), narration -> [[old, new]]")
    a = ap.parse_args()
    out = pathlib.Path(a.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    d = load(data.client())
    work = pathlib.Path(tempfile.mkdtemp(prefix="v3_", dir=out.parent))
    narration = list(NARRATION)
    if a.screens:
        repl = load_screens(a.screens, a.screens_map)
        for j, (key, narr) in enumerate(narration):
            for old, new in repl.get(key, []):
                if old not in narr:
                    raise SystemExit(f"narration of {key}: {old!r} not found")
                narr = narr.replace(old, new)
            narration[j] = (key, narr)
    audio = None if a.no_audio else tts([n for _, n in narration], work, a.voice)
    scenes = plan(audio, narration)
    spans = timeline([s[2] for s in scenes])
    cues_by = [subtitle_cues(n, PAD, sp) for (_, n, _, sp) in scenes]
    total = spans[-1][1]

    # narration text, subtitles and cut points
    lines, srt, k = [], [], 1
    for (key, narr, dur, _), (t0, t1), cues in zip(scenes, spans, cues_by):
        tag = f"  [PLACEHOLDER: cut in '{PLACEHOLDERS[key]}' recording from {t0:.1f} s to {t1:.1f} s]" \
            if key in PLACEHOLDERS and key not in SCREENS else (f"  [real screens: {len(SCREENS[key])} stills]"
                                                                 if key in SCREENS else "")
        lines.append(f"{srt_time(t0)[:-4]} - {srt_time(t1)[:-4]}  ({dur:.1f} s)  {key}{tag}\n{narr}\n")
        for c0, c1, s in cues:
            srt.append(f"{k}\n{srt_time(t0 + c0)} --> {srt_time(t0 + c1)}\n{s}\n")
            k += 1
    out.with_name(out.stem + "_narration.txt").write_text("\n".join(lines) + f"\nTotal {total:.1f} s\n",
                                                          encoding="utf-8")
    out.with_suffix(".srt").write_text("\n".join(srt), encoding="utf-8")
    print("\n".join(lines))
    print(f"total {total:.1f} s, audio: {'yes (' + a.voice + ')' if audio else 'no'}")

    fig = plt.figure(figsize=(W / DPI, H / DPI), dpi=DPI)
    if a.preview:
        for g in [float(x) for x in a.preview.split(",")]:
            for (key, _, dur, _), (t0, t1), cues in zip(scenes, spans, cues_by):
                if g < t1:
                    draw(fig, key, g - t0, dur, d, cues)
                    fig.savefig(out.parent / f"v3{'_real' if a.screens else ''}_preview_{g:05.1f}s_{key}.png", dpi=DPI)
                    break
        plt.close(fig)
        return

    import imageio_ffmpeg
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    video = work / "video.mp4"
    writer = imageio_ffmpeg.write_frames(str(video), (W, H), fps=a.fps, codec="libx264", pix_fmt_in="rgb24",
                                         pix_fmt_out="yuv420p", quality=None, macro_block_size=8,
                                         output_params=["-crf", "18", "-preset", "medium"])
    writer.send(None)
    frame_total = 0
    for (key, _, dur, _), (t0, t1), cues in zip(scenes, spans, cues_by):
        # frames by global time, so audio and video stay aligned over the whole film
        while frame_total / a.fps < t1:
            draw(fig, key, frame_total / a.fps - t0, dur, d, cues)
            fig.canvas.draw()
            writer.send(np.ascontiguousarray(np.asarray(fig.canvas.buffer_rgba())[:, :, :3]))
            frame_total += 1
        print(f"  {key:9} done ({frame_total / a.fps:.0f} / {total:.0f} s)", flush=True)
    writer.close()
    plt.close(fig)

    if audio:
        prm = wav_info(audio[0])[0]
        rate, width, ch = prm.framerate, prm.sampwidth, prm.nchannels
        buf = bytearray()
        for (key, _, dur, sp), (t0, t1), p in zip(scenes, spans, audio):
            target = int(round(t0 * rate)) * width * ch
            buf += b"\0" * max(0, target - len(buf))  # keep each scene's narration at its own start
            buf += b"\0" * (int(PAD * rate) * width * ch)
            buf += wav_info(p)[1]
        buf += b"\0" * max(0, int(round(total * rate)) * width * ch - len(buf))
        full = out.with_suffix(".wav")
        with wave.open(str(full), "wb") as w:
            w.setnchannels(ch)
            w.setsampwidth(width)
            w.setframerate(rate)
            w.writeframes(bytes(buf))
        cmd = [ff, "-y", "-i", str(video), "-i", str(full), "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
               "-ar", "48000", "-shortest", "-movflags", "+faststart", str(out)]
    else:
        cmd = [ff, "-y", "-i", str(video), "-c:v", "copy", "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True, capture_output=True)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
