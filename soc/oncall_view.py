"""What only the on-call screen needs on top of the shared look (soc/look.py): the decision panel, its HTML
blocks and its chart. Values in, markup out. Every value is escaped: network names come from a log, and some
sentences from a model."""
import math
import time
from html import escape
from urllib.parse import quote

import altair as alt
import pandas as pd

from soc import risk
from soc.agents import pipeline
from soc.look import (CHART, block, chip, eyebrow, icon, label, note, pill, script, top,  # noqa: F401
                      watch)  # some of these are for soc/oncall.py

STYLE = """<style>
/* The decision: one surface, a red alert bar on top, the recommendation and the other responses underneath.
   Built from the shared tokens and components (soc/look.py); only sizes and the red bar are its own. */
.st-key-hero {gap:0; border-color:rgba(255,107,99,.7); background:#1e1e1e;
  box-shadow:0 0 0 4px rgba(196,43,35,.1), 0 0 56px -14px rgba(229,72,62,.5), 0 28px 60px -28px #000}
.st-key-hero::before {--t:var(--red-hi)}
.st-key-hero:has(.banner.new) {animation:rise .28s var(--ease) backwards, sweep 1.3s ease-in-out .3s 3}
.banner {background:linear-gradient(90deg, #c42b23, #a3241d); color:#fff;
  box-shadow:inset 0 2px 0 var(--red-hi); border-bottom:1px solid rgba(255,107,99,.45); padding:20px 26px 20px;
  display:flex; gap:18px; align-items:center; position:relative; overflow:hidden}
/* A light that runs along the top edge of the alert bar while it waits */
@keyframes scan {from {transform:translateX(-100%)} to {transform:translateX(500%)}}
.banner::after {content:""; position:absolute; top:0; left:0; width:22%; height:2px;
  background:linear-gradient(90deg, transparent, #fff, transparent); animation:scan 5s linear infinite}
/* The beacon: a small, quiet radar. A core, one thin ring, and a faint sweep that turns slowly. */
@keyframes turn {to {transform:rotate(1turn)}}
.banner .dot {position:relative; width:22px; height:22px; flex:none; margin-left:0; border-radius:50%;
  border:1px solid rgba(255,255,255,.28); background:radial-gradient(circle, #fff 0 2.5px, transparent 3.5px)}
.banner .dot::before {content:""; position:absolute; inset:0; border-radius:50%;
  background:conic-gradient(from 0deg, transparent 0 62%, rgba(255,255,255,.4) 100%);
  animation:turn 4s linear infinite}
.banner .eyebrow {color:#ffc9c5}
.banner h1 {font-size:27px; margin-top:4px}
.banner p {color:var(--text)}
.banner .wait {margin-left:auto; text-align:right; flex:none; font-family:var(--mono); font-size:11px;
  letter-spacing:.09em; text-transform:uppercase; color:#ffc9c5}
.banner .clock {font-size:30px; letter-spacing:0; color:#fff; text-shadow:0 0 18px rgba(255,255,255,.35)}
.banner .wait .ico {font-size:17px; color:#ffc9c5; vertical-align:.15em}
.banner .wait .clock::after {content:""; display:block}
.st-key-hero-body {padding:24px 26px 22px}
.st-key-hero-body [data-testid="stColumn"] > [data-testid="stVerticalBlock"] {height:100%; gap:.75rem}
.st-key-hero-body [data-testid="stLayoutWrapper"]:has(> .st-key-rec) {flex:1; display:flex; flex-direction:column}
.st-key-rec {flex:1; background:#2a2a2a; border:1px solid rgba(255,255,255,.4); border-radius:var(--r);
  padding:22px 24px 24px; gap:1rem}
.st-key-rec:has([data-testid="stSpinner"]), .st-key-rec:has(.rec.trace) {animation:working 1.6s ease-in-out infinite}
@keyframes working {50% {border-color:rgba(232,169,58,.7)}}
.st-key-rec > :last-child {margin-top:auto}
.st-key-rec .aot .eyebrow {color:var(--amber)}
.rec h2 {font-size:31px; margin:8px 0 12px}
.rec p {font-size:16px; line-height:1.55; margin-bottom:12px; max-width:66ch; color:var(--dim)}
.rec p b {font-weight:600; color:#fff}
.rec .alert {color:#fff; border:1px solid rgba(255,107,99,.55); background:rgba(196,43,35,.14); border-radius:var(--r);
  padding:10px 14px; font-size:15px; font-weight:500}
.rec .small {font-size:13px; color:var(--muted)}
.rec.none h2 {font-size:24px}
.st-key-rec:has(.rec.trace) > :last-child {margin-top:0}
.rec.trace ol {list-style:none; margin:12px 0; padding:0}
.rec.trace li {display:flex; gap:12px; margin:0; padding:7px 0; border-top:1px solid var(--edge); font-size:14px;
  color:var(--dim)}
.rec.trace li b {flex:0 0 96px; font-family:var(--mono); font-size:11px; font-weight:600; letter-spacing:.07em;
  text-transform:uppercase; color:var(--muted); padding-top:2px}
.rec.trace li span {min-width:0; overflow-wrap:anywhere}
.ring img {display:block; width:100%; height:auto}
.ring-note {font-family:var(--mono); font-size:11px; line-height:1.5; color:var(--muted); text-align:center;
  overflow-wrap:anywhere}
.feed {display:flex; flex-direction:column; gap:6px}
.feed div {display:flex; gap:8px; font-size:12px; line-height:1.4; color:var(--dim)}
.feed time {flex:none; font-family:var(--mono); font-size:10px; color:var(--faint); padding-top:2px}
.feed span {min-width:0; overflow-wrap:anywhere}
.feed .failed span, .feed .error span {color:var(--red-hi)}
.feed.past {opacity:.6}
[class*="st-key-card-alt-"]:has(button:disabled) {opacity:.55}
[class*="st-key-card-alt-"] {background:#242424; border:1px solid var(--edge-2); border-radius:var(--r); padding:16px 18px 18px; gap:.6rem}
.alt h3 {font-size:18px; margin-bottom:4px}
.alt p {font-size:14px; color:var(--muted)}

.stApp .st-key-hero-body button {min-height:42px}
.stApp .st-key-rec [class*="st-key-approve-"] button {min-height:58px}
.stApp .st-key-rec [class*="st-key-approve-"] button p {font-size:15px; letter-spacing:.1em}
.stApp .st-key-rec [class*="st-key-approve-"] button p::before {content:""; --i:var(--ico-check); margin-right:.6em}
.stApp .st-key-hero-body .st-key-escalate button p::after {content:""; --i:var(--ico-arrow-up-right); margin-left:.4em}
.stApp .st-key-hero-body .st-key-escalate button {border:0; background:transparent; min-height:0; padding:4px 0}
.stApp .st-key-hero-body .st-key-escalate button, .stApp .st-key-hero-body .st-key-escalate button > div {
  justify-content:flex-start; text-align:left}
.stApp .st-key-hero-body .st-key-escalate button p {color:var(--link-dark); text-decoration:underline;
  text-underline-offset:3px}
.stApp .st-key-hero-body .st-key-escalate button:hover p {color:#fff}

/* Panels under the decision */
.st-key-panel-forecast {padding:22px 24px 18px; gap:.5rem}
.axis {display:flex; font-family:var(--mono); font-size:10px; letter-spacing:.07em; text-transform:uppercase;
  color:var(--faint)}
.panel.stands .eyebrow {color:var(--amber)}
.fact {display:grid; grid-template-columns:minmax(0, 1fr) minmax(0, 1.1fr); gap:16px; margin-top:14px;
  padding-top:14px; border-top:1px solid var(--edge)}
.fact .num {font-size:19px}
.fact:has(.num.dim) p {color:var(--faint)}
.fact p {font-size:13px; line-height:1.45; color:var(--muted)}
.calm {padding:34px 28px}
.calm h1 {font-size:26px; margin-bottom:6px}

@media (max-width:760px) {
  .banner {flex-wrap:wrap; padding:18px}
  .banner > div {flex:1 1 0; min-width:0}
  .banner h1 {font-size:21px; overflow-wrap:anywhere}
  .banner > .wait {flex:1 0 100%; margin-left:40px; text-align:left}
  .st-key-hero-body {padding:16px}
  .rec h2 {font-size:24px}
}
</style>"""



def clock(seconds):
    m, s = divmod(max(0, int(seconds)), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m:02}:{s:02}"


def header(high, watch, quiet, badge):
    pills = (pill(f"{high:,} high" + (", act now" if high else ""), "act" if high else "quiet", "queue/high")
             + pill(f"{watch:,} to watch", "" if watch else "quiet", "queue/watch") + pill(f"{quiet:,} quiet", "quiet", "queue/quiet"))
    return top("On-call queue", pills, badge, ico="radar")


def headline(c):
    if c["compromise"]:
        return f"Possible compromise: a login from {c['net']} got through"
    return f"{c['net']} is heading to {risk.times(c['ratio'])} times the threshold within 6 hours"


def banner(c, since, new):
    kind = "Possible compromise" if c["compromise"] else "High severity"
    return block(
        f'<span class="dot"></span><div><p class="eyebrow">{chip("New") if new else ""}{icon("shield-alert")}{kind}, decision required</p>'
        f'<h1>{escape(headline(c))}</h1></div><div class="wait">{icon("timer")}<span class="num clock" data-since="{since:.0f}">'
        f'{clock(time.time() - since)}</span>waiting for a human decision</div>', "banner new" if new else "banner")


def _sentence(text):
    text = str(text).strip()
    text = text[:1].upper() + text[1:]
    return text if not text or text[-1] in ".!?…" else text + "."


def recommendation(c, incident, action_title):
    checked = "downgraded by the critic" if incident["downgraded"] else "checked by the critic"
    why = " ".join(_sentence(r) for r in incident["reasons"]) or "The agents gave no reason."
    alert = ""
    if c["compromise"]:
        alert = ('<p class="alert">Check this login first (see Evidence below). A firewall rule does not contain a '
                 "compromise: open sessions and stolen passwords stay as they are.</p>")
    small = " ".join([f"Confidence: {incident['confidence']}."] + incident["guardrails"])
    return block(
        f'<p class="eyebrow">{icon("brain")}Recommended by the agent, {checked}</p><h2>{escape(action_title)}</h2>{alert}'
        f"<p><b>Why.</b> {escape(why)} <b>Critic:</b> {escape(_sentence(incident['critic_note']))}</p>"
        f"<p><b>Risk if wrong.</b> {escape(_sentence(incident['risk']))} Re-evaluate after 6 hours, by a human: "
        f'nothing is forecast beyond that.</p><p class="small">{escape(small)}</p>', "rec")


def no_recommendation(failure):
    if failure and "cut off" in failure:  # the same request is not paid for twice (soc/observability.py)
        failure += (". Retry repeats this answer from the cache until the reply cap (SOC_MAX_OUTPUT_ORCHESTRATOR, "
                    "_CRITIC, _DRAFTER) is raised.")
    return block(
        f'<p class="eyebrow">{icon("triangle-alert")}No recommendation</p><h2>The agents could not analyse this network</h2>'
        f"<p>{escape(failure or 'No answer yet.')}</p><p><b>Nothing is recommended.</b> Read the forecast and the "
        "evidence below, then choose a response or escalate.</p>", "rec none")


def waiting(text):
    return block(f'<p class="eyebrow">{icon("timer")}No recommendation yet</p><h2>Waiting for the agents</h2>'
                 f"<p>{escape(text)}</p><p>You can already choose a response or escalate.</p>", "rec none")


def agent_pills(analysing, now):
    """The chain of agents: done, at work, or waiting. `analysing` may be None: all of them wait."""
    done = {s["agent"]: s for s in (analysing or {}).get("steps", [])}
    running = (analysing or {}).get("running", {})  # {agent: since}, in the order they began
    return " → ".join(
        pill(f"{a} ✓ {done[a]['seconds']:.1f} s") if a in done else
        pill(f"{a} · {max(0, now - running[a]):.0f} s", "warn live") if a in running else pill(a, "quiet")
        for a in pipeline.AGENTS)


def live_summary(status, trace, live, interval, now):
    """The live loop in one line: (state, headline, detail). state: "off", "busy", "idle" or "error"."""
    if not live:
        return "off", "Paused", "nothing is read and no agent is working"
    if analysing := status.get("analysing"):
        if "steps" not in analysing:  # a loop started by older code
            return "busy", f"Analysing {analysing['net']}", ""
        current = list(analysing["running"])[-1:]
        found = [f"{s['agent']}: {s['result']}" for s in analysing["steps"][-1:]]
        doing = [f"{current[0]} at work, {max(0, now - analysing['started']):.0f} s"] if current else []
        return "busy", f"Analysing {analysing['net']}", " · ".join(doing + found)
    if status.get("error"):
        return "error", "Cannot read the data", status["error"]
    if "at" not in status:
        return "idle", "Starting", "waiting for the first read"
    age = max(0, now - status["at"])
    detail = [f"next read in {interval - age:.0f} s" if age < interval else "reading now"]
    if status.get("held"):
        detail.append(f"{len(status['held'])} held back")
    detail += [f"last: {e['text']}" for e in [e for e in trace if e["kind"] in ("done", "failed")][-1:]]
    return "idle", "Watching", " · ".join(detail)


STATIONS = ("watch", *pipeline.AGENTS)
AMBER, DIM, FAINT, EDGE = "#e8a93a", "#cfcfcf", "#6c6c6c", "#333333"


def _point(turn, radius):
    """A point of the ring: `turn` goes from 0 (top) to 1, clockwise."""
    a = 2 * math.pi * turn - math.pi / 2
    return 150 + radius * math.cos(a), 112 + radius * math.sin(a)


def _arc(first, last, radius=72):
    """The smooth stretch of ring between two turns, as an SVG path."""
    (x1, y1), (x2, y2) = _point(first, radius), _point(last, radius)
    return f"M{x1:.1f} {y1:.1f}A{radius} {radius} 0 0 1 {x2:.1f} {y2:.1f}"


def ring_svg(state, done, running):
    """The loop as a ring: watching and the five agents as stations, fine arcs between them. It depends only on
    who is done and who is at work, never on the clock: the picture is replaced at a change only, so its animations
    run on smoothly."""
    n, current = len(STATIONS), (list(running)[-1] if running else "watch" if state == "idle" else None)
    kinds = {s: "run" if s in running or s == current else "done" if s in done or (s == "watch" and state == "busy")
             else "wait" for s in STATIONS}
    colour = {"run": AMBER, "done": DIM, "wait": FAINT}
    parts = []
    for i, name in enumerate(STATIONS):
        turn, after = i / n, STATIONS[(i + 1) % n]
        x, y = _point(turn, 72)
        into = kinds[after]  # the edge leading to the next station
        edge = AMBER if into == "run" and state == "busy" else DIM if into == "done" else EDGE
        flow = ' class="flow"' if into == "run" and state == "busy" else ""
        parts.append(f'<path{flow} d="{_arc(turn + .022, turn + 1 / n - .022)}" fill="none" stroke="{edge}" '
                     'stroke-width="1.3" stroke-linecap="round"/>')
        parts.append(f'<line x1="150" y1="112" x2="{x:.1f}" y2="{y:.1f}" stroke="{EDGE}" stroke-width=".6" '
                     'stroke-dasharray="1 4"/>')
        kind = kinds[name]
        if kind == "run":
            parts.append(f'<circle class="halo" cx="{x:.1f}" cy="{y:.1f}" r="11" fill="{AMBER}"/>')
        if name == current:
            parts.append(f'<circle class="spin" cx="{x:.1f}" cy="{y:.1f}" r="9" fill="none" stroke="{AMBER}" '
                         f'stroke-dasharray="5 4" style="transform-origin:{x:.1f}px {y:.1f}px"/>')
        fill = colour[kind] if kind != "wait" else "#121212"
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{fill}" stroke="{colour[kind]}" stroke-width="1.2"/>')
        lx, ly = _point(turn, 93)
        anchor = "middle" if abs(lx - 150) < 10 else "start" if lx > 150 else "end"
        label_text = {"orchestrator": "ORCH", "watch": "WATCH"}.get(name, name.upper())
        parts.append(f'<text x="{lx:.1f}" y="{ly + 3:.1f}" text-anchor="{anchor}" fill="{colour[kind]}">'
                     f"{label_text}</text>")
    for i in range(72):  # a fine scale inside the ring, longer at every station
        long = i % (72 // n) == 0
        (x1, y1), (x2, y2) = _point(i / 72, 62 if long else 64.5), _point(i / 72, 67)
        parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                     f'stroke="{FAINT if long else EDGE}" stroke-width=".7"/>')
    parts.append(f'<circle cx="150" cy="112" r="78" fill="none" stroke="{EDGE}" stroke-width=".5" '
                 'stroke-dasharray="1 3"/>')
    parts.append(f'<circle class="orbit" cx="150" cy="112" r="50" fill="none" stroke="{FAINT}" stroke-width=".7" '
                 'stroke-dasharray="40 18 6 18"/>')
    if state in ("idle", "busy"):  # a soft light that travels round the whole ring
        for width, alpha in ((6, .10), (3, .22), (1.4, .75)):
            parts.append(f'<circle class="shim" cx="150" cy="112" r="72" pathLength="100" fill="none" '
                         f'stroke="#ffe2a6" stroke-width="{width}" stroke-opacity="{alpha}" stroke-dasharray="9 91" '
                         'stroke-linecap="round" transform="rotate(-90 150 112)"/>')
    middle = {"off": "PAUSED", "error": "NO DATA", "idle": "WATCHING"}.get(state, (current or "").upper())
    hot = AMBER if state in ("idle", "busy") else "#ff6b63" if state == "error" else FAINT
    parts.append(f'<circle class="core" cx="150" cy="112" r="40" fill="#0f0f0f" stroke="{EDGE}"/>')
    parts.append(f'<text x="150" y="115" text-anchor="middle" fill="{hot}" class="mid">{escape(middle)}</text>')
    style = ("text{font:600 9px ui-monospace,Menlo,monospace;letter-spacing:.08em}.mid{font-size:9px}"
             "@keyframes shim{to{stroke-dashoffset:-100}}.shim{animation:shim 5s linear infinite}"
             "@keyframes flow{to{stroke-dashoffset:-14}}.flow{stroke-dasharray:4 3;animation:flow .9s linear infinite}"
             "@keyframes halo{0%,100%{opacity:.08}50%{opacity:.32}}.halo{animation:halo 2.2s ease-in-out infinite}"
             "@keyframes spin{to{transform:rotate(360deg)}}.spin{animation:spin 6s linear infinite}"
             "@keyframes core{50%{stroke:#6a5224}}.core{animation:core 3.6s ease-in-out infinite}"
             ".orbit{transform-origin:150px 112px;animation:spin 24s linear infinite}"
             "@media (prefers-reduced-motion:reduce){*{animation:none!important}}")
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 224"><style>{style}</style>'
            f'{"".join(parts)}</svg>')


def loop_ring(status, live, state):
    """The ring as an image: its own document, so its styles and animations stay inside it."""
    analysing = (status.get("analysing") or {}) if live else {}
    svg = ring_svg(state, {s["agent"] for s in analysing.get("steps", [])}, list(analysing.get("running", {})))
    return block(f'<img alt="The live loop" src="data:image/svg+xml,{quote(svg)}">', "ring")


def ring_note(head, detail, state):
    """The line under the ring: what changes every second is kept out of the picture."""
    text = detail if state == "idle" else f"{head} · {detail.split(' · ')[0]}" if detail else head
    return block(escape(text), "ring-note")


def agent_trace(analysing, now):
    """In place of the recommendation while the agents work on this network: who is at work, and what is in."""
    running, pills = analysing["running"], agent_pills(analysing, now)
    results = "".join(f"<li><b>{escape(s['agent'])}</b><span>{escape(s['result'])}</span></li>"
                      for s in analysing["steps"])
    current = list(running)[-1] if running else None
    doing = f'<li><b>{escape(current)}</b><span class="shimmer">Working…</span></li>' if current else ""
    return block(
        f'<p class="eyebrow">{icon("brain")}Agents at work · {max(0, now - analysing["started"]):.0f} s</p>'
        f'<h2>Analysing {escape(analysing["net"])}</h2><div class="steps">{pills}</div><ol>{results}{doing}</ol>'
        "<p>You can already choose a response or escalate.</p>", "rec none trace")


def activity(trace, live, shown=8):
    """The trace of the live loop, newest first. A "begin" is listed only while it is the latest thing that happened."""
    entries = [e for i, e in enumerate(trace) if e["kind"] != "begin" or (live and i == len(trace) - 1)]
    lines = ""
    for e in reversed(entries[-shown:]):
        times = f" (x{e['count']})" if e.get("count") else ""
        shimmer = ' class="shimmer"' if e["kind"] == "begin" else ""
        lines += (f'<div class="{escape(e["kind"])}"><time>{time.strftime("%H:%M:%S", time.localtime(e["at"]))}</time>'
                  f'<span{shimmer}>{escape(e["text"] + times)}</span></div>')
    return block(lines, "feed" if live else "feed past")


def alternative(c, choice, name, side_effect, off):
    if off:
        text = f"Not offered: {off}."
    elif choice == "monitor":
        text = ("Risk if wrong: " + (f"in the worst case about {c['q90']:,.0f} attempts arrive in the next 6 hours "
                                     "before anyone acts." if c["q90"] is not None else
                                     "nothing stops this source while you watch."))
    else:
        text = f"Risk if wrong: {side_effect.rstrip('.')}."
    ico = {"block": "ban", "rate_limit": "gauge", "monitor": "eye"}[choice]
    return block(f"<h3>{icon(ico)}{escape(name)}</h3><p>{escape(text)}</p>", "alt")


def row(c, incident, new):
    what = ("possible compromise: a login got through" if c["compromise"]
            else f"heading to {risk.times(c['ratio'])} times the threshold within 6 hours")
    if incident:
        what += f" · agent recommends {incident['action'].replace('_', ' ')}"
    return block(f'<b class="num">{escape(c["net"])}</b><span>{chip("New") if new else ""}{escape(what)}</span>', "line")


def figures(c):
    def figure(label, value, kind=""):
        shown = "–" if value is None else f"{value:,.0f}"
        return f'<div><span>{label}</span><b class="num {kind}"{watch(f"{c['id']}/{label}")}>{shown}</b></div>'

    title = "Why now: the forecast" if c["forecast"] else "No forecast for this network: the login is the risk"
    return block(f'{label(title, "trending-up")}<div class="figures">'
                 + figure("Last 6 h", c["last_6h"], "dim") + figure("Next 6 h, median", c["median"], "amber")
                 + figure("Worst case (q90)", c["q90"], "dim") + figure("Threshold", c["threshold"], "dim") + "</div>")


def chart(c):
    """Failed logins per hour: the last 24 h, then the forecast and its band, against the threshold's hourly pace."""
    seen = pd.DataFrame(c["history"][-24:], columns=["date", "value"]).assign(date=lambda d: pd.to_datetime(d.date))
    now, pace = seen.iloc[-1], c["threshold"] / 6
    x = alt.X("date:T", axis=None, scale=alt.Scale(nice=False))
    y = lambda col: alt.Y(f"{col}:Q", axis=None)
    layers = [alt.Chart(pd.DataFrame({"value": [pace]})).mark_rule(color=CHART["threshold"], strokeDash=[6, 4]).encode(y=y("value")),
              alt.Chart(pd.DataFrame({"date": [seen.date.iloc[0]], "value": [pace], "text": ["threshold, per hour"]}))
              .mark_text(color=CHART["threshold"], align="left", dx=4, dy=-9, fontSize=10, font=CHART["font"]).encode(x=x, y=y("value"), text="text:N")]
    end = now.value
    if c["forecast"]:
        f = pd.DataFrame(c["forecast"], columns=["date", "q10", "median", "q90"])
        f["date"] = pd.to_datetime(f.date)
        f = pd.concat([pd.DataFrame([{"date": now.date, "q10": now.value, "median": now.value, "q90": now.value}]), f],
                      ignore_index=True)  # the band fans out from the last hour seen
        end = f.date.iloc[-1]
        tip = [alt.Tooltip("date:T", format="%d %b %H:00", title="hour"), alt.Tooltip("median:Q", format=",.0f"),
               alt.Tooltip("q10:Q", format=",.0f"), alt.Tooltip("q90:Q", format=",.0f")]
        layers += [alt.Chart(f).mark_area(color=CHART["band"], opacity=0.6).encode(x=x, y=y("q10"), y2="q90:Q"),
                   alt.Chart(f).mark_line(color=CHART["median"], strokeDash=[7, 4], strokeWidth=2.5)
                   .encode(x=x, y=y("median"), tooltip=tip)]
    top = max([seen.value.max(), pace] + [r[3] for r in c["forecast"]]) * 1.08
    mark = pd.DataFrame({"date": [now.date], "text": ["now"], "value": [top]})
    layers += [alt.Chart(seen).mark_line(color=CHART["seen"], strokeWidth=2.5).encode(
                   x=x, y=y("value"), tooltip=[alt.Tooltip("date:T", format="%d %b %H:00", title="hour"),
                                               alt.Tooltip("value:Q", format=",.0f", title="failed logins")]),
               alt.Chart(mark).mark_rule(color="#666666", strokeDash=[2, 3]).encode(x=x),
               alt.Chart(mark).mark_text(color="#d0d0d0", align="left", dx=7, dy=8, fontSize=10, font=CHART["font"])
               .encode(x=x, y=y("value"), text="text:N")]
    return (alt.layer(*layers).properties(height=170, background="transparent",
                                          padding={"left": 0, "right": 0, "top": 4, "bottom": 2})
            .configure_view(stroke=None))


def chart_axis(c):
    """The two labels under the chart, split where `now` falls."""
    seen, ahead = max(1, len(c["history"][-24:]) - 1), len(c["forecast"])
    right = f'<span style="flex:{ahead};text-align:right">forecast, next {ahead} h</span>' if ahead else ""
    return block(f'<span style="flex:{seen}">observed, last 24 h (failed logins per hour)</span>{right}', "axis")


def stands_out(c):
    facts, rows = c["facts"], []  # each: figure, sentence, emphasis ("hot", "" or "dim": see Emphasis in look.py)
    if c["pace"]:
        rows.append((f"x{risk.times(c['pace'])} in 2 h", "Attempts in the last 2 hours against the 2 hours before.",
                     "" if c["pace"] >= 2 else "dim"))
    ips = facts["distinct_ips"]
    rows.append((risk.count(ips, "source"), "Distinct addresses in this network over 24 h"
                 + (": a distributed campaign." if ips >= 5 else "."), "" if ips >= 5 else "dim"))
    known = c["known_logins"]
    if c["compromise"]:
        text = "A login got through after failed attempts: check it before anything else."
    elif known:
        text = "Logins from this network were accepted before: a block could lock out a real user."
    else:
        text = "No login from this network was ever accepted: a block cuts nobody we know."
    rows.append((risk.count(known, "known login"), text, "hot" if c["compromise"] else "" if known else "dim"))
    body = "".join(f'<div class="fact"><b class="num {k}">{escape(n)}</b><p>{escape(t)}</p></div>' for n, t, k in rows)
    return block(f'{label("What stands out", "scan-search")}{body}', "panel stands")


def trust(c, s):
    """How often this alert rule was right in the backtest, next to the simple rule it has to beat."""
    alerts = s["caught"] + s["false_alarms"] if s else 0
    if c["level"] != "act":
        title, text = "A fact from the log", "This alert does not come from the forecast, so its backtest does not apply."
    elif not alerts:
        title, text = "No backtest on record", "Nothing says yet how often this alert is right."
    else:
        tenths = 10 * s["caught"] // alerts  # rounded down: never better than measured
        title = f"Right {tenths} times out of 10"
        text = (f"Held-out backtest of {risk.count(round(s['held_out_hours'] / 24), 'day')}: {s['caught']:,} of "
                f"{s['at_risk']:,} at-risk windows caught, {risk.count(s['false_alarms'], 'false alarm')}. The simple "
                f"rule: {s['caught_simple']:,} caught, {risk.count(s['false_alarms_simple'], 'false alarm')}.")
    return block(f'{label("Can I trust this alert?", "badge-check")}<h3>{escape(title)}</h3>'
                 f'<p class="body">{escape(text)}</p>', "panel")


def this_run(incident, url):
    usage = incident["usage"]
    cost = (f"cost ${usage['cost_usd']:.4f}" if usage["cost_usd"] is not None
            else f"{usage['input_tokens'] + usage['output_tokens']:,} tokens")
    critic = "downgraded the proposal" if incident["downgraded"] else "kept the proposal"
    who = "Mock agents, no model called" if incident["mocked"] else "Data agent, forecast agent, orchestrator, critic, drafter"
    link = (f'<a href="{escape(url)}" target="_blank" rel="noopener">Open the Langfuse trace</a>' if url
            else "No trace recorded.")
    text = f"{who}. Latency {incident['seconds']:.1f} s, {cost}, critic {critic}."
    return block(f'{label("This run", "brain")}<p class="body" style="margin-top:8px"> {escape(text)}<br>{link}</p>', "panel")


def calm(title, text):
    return block(f"<h1>{escape(title)}</h1><p>{escape(text)}</p>", "panel calm")


def unreadable(error):
    return block(f'<span class="dot"></span><div><p class="eyebrow">{icon("triangle-alert")}This is not an all-clear</p>'
                 "<h1>The forecast could not be read, so this screen cannot tell whether a network is at risk</h1>"
                 f"<p>{escape(error)}</p></div>", "banner")


def decided(c, verdict, d):
    comment = f' · "{d["comment"]}"' if d.get("comment") else ""
    failed = f" Not stored in ClickHouse: {d['store_error']}" if d.get("store_error") else ""
    score = f" · recommendation scored {d['score']}/10" if d.get("score") is not None else ""
    return block(f"<p><b>{escape(c['net'])}</b> · {escape(verdict + score + comment + failed)}</p>")
