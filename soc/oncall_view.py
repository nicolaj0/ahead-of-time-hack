"""What only the on-call screen needs on top of the shared look (soc/look.py): the decision panel, its HTML
blocks and its chart. Values in, markup out. Every value is escaped: network names come from a log, and some
sentences from a model."""
import time
from html import escape

import altair as alt
import pandas as pd

from soc import risk
from soc.look import CHART, block, eyebrow, note, pill, top  # noqa: F401  (eyebrow, note: used by soc/oncall.py)

STYLE = """<style>
/* The decision: one block, red on top, light underneath */
.st-key-hero {gap:0}
.banner {background:var(--red); color:#fff; border-radius:12px 12px 0 0; padding:20px 28px 24px; display:flex;
  gap:20px; align-items:center}
.banner .dot {width:16px; height:16px; border-radius:50%; background:#fff; flex:none; margin-left:0}
.banner .eyebrow {color:#fff}
.banner h1 {font-size:34px; line-height:1.15}
.banner .wait {margin-left:auto; text-align:right; flex:none; font-size:14px}
.banner .clock {display:block; font-size:34px; font-variant-numeric:tabular-nums}
.st-key-hero-body {background:var(--light); border-radius:0 0 12px 12px; padding:26px 28px 24px; color:var(--ink)}
.st-key-hero-body .aot {color:var(--ink)}
.st-key-hero-body .aot .eyebrow {color:var(--muted-ink)}
.st-key-hero-body [data-testid="stColumn"] > [data-testid="stVerticalBlock"] {height:100%; gap:.75rem}
.st-key-hero-body [data-testid="stLayoutWrapper"]:has(> .st-key-rec) {flex:1; display:flex; flex-direction:column}
.st-key-rec {flex:1; background:var(--card); border:3px solid var(--ink); border-radius:12px; padding:24px 26px 26px;
  gap:1rem}
.st-key-rec > :last-child {margin-top:auto}
.st-key-rec .aot .eyebrow {color:var(--amber-ink)}
.rec h2 {font-size:38px; margin:8px 0 12px}
.rec p {font-size:17px; margin-bottom:12px; max-width:62ch}
.rec .alert {border:2px solid var(--red); border-radius:8px; padding:10px 14px; font-size:15px; font-weight:600}
.rec .small {font-size:13px; color:var(--muted-ink)}
.rec.none h2 {font-size:28px}
.hint {font-size:14px; color:var(--muted-ink) !important}
[class*="st-key-card-alt-"] {background:var(--card); border:1.5px solid #8b97a8; border-radius:12px;
  padding:16px 19px 18px; gap:.6rem}
.alt h3 {font-size:22px; margin-bottom:4px}
.alt p {font-size:15px; color:var(--muted-ink)}

.stApp .st-key-hero-body button {border-radius:8px; border:2px solid var(--ink); background:var(--card); color:var(--ink);
  min-height:46px}
.stApp .st-key-hero-body button p {font-family:var(--body); font-size:16px; font-weight:600}
.stApp .st-key-hero-body button:hover, .stApp .st-key-hero-body button:focus-visible {background:#e8edf5; color:var(--ink);
  border-color:var(--ink)}
.stApp .st-key-hero-body button:focus-visible {outline:3px solid var(--link); outline-offset:2px}
.stApp .st-key-hero-body button:disabled {border-color:#c3cad5; color:#8b97a8; background:var(--card)}
.stApp .st-key-rec [class*="st-key-approve-"] button {background:var(--ink); color:#fff; min-height:68px}
.stApp .st-key-rec [class*="st-key-approve-"] button p {font-size:22px; font-weight:700}
.stApp .st-key-rec [class*="st-key-approve-"] button:hover, .stApp .st-key-rec [class*="st-key-approve-"] button:focus-visible {
  background:#1c3257; color:#fff}
.stApp .st-key-hero-body .st-key-escalate button {border:0; background:transparent; min-height:0; padding:4px 0}
.stApp .st-key-hero-body .st-key-escalate button, .stApp .st-key-hero-body .st-key-escalate button > div {justify-content:flex-start;
  text-align:left}
.stApp .st-key-hero-body .st-key-escalate button p {color:var(--link); text-decoration:underline; font-size:15px}
.stApp .st-key-hero-body .st-key-escalate button:hover {background:transparent}
.st-key-hero-body [data-testid="stSpinner"] {color:var(--ink)}

/* Dark panels */
[class*="st-key-row-"] {background:var(--panel); border:1px solid var(--edge); border-radius:12px; padding:10px 18px}
.st-key-panel-forecast {padding:22px 24px 18px; gap:.5rem}
.axis {display:flex; font-size:12px; color:var(--muted)}
.panel.stands .eyebrow {color:var(--amber)}
.fact {display:grid; grid-template-columns:minmax(0, 1fr) minmax(0, 1.1fr); gap:16px; margin-top:14px}
.fact .num {font-size:23px}
.fact p {font-size:14px; line-height:1.4}
.calm {padding:34px 28px}
.calm h1 {font-size:30px; margin-bottom:6px}
.limits {font-size:13px; color:var(--muted) !important}

@media (max-width:760px) {
  .banner {flex-wrap:wrap; padding:18px}
  .banner > div {flex:1 1 0; min-width:0}
  .banner h1 {font-size:26px; overflow-wrap:anywhere}
  .banner > .wait {flex:1 0 100%; margin-left:36px; text-align:left}
  .st-key-hero-body {padding:16px}
  .rec h2 {font-size:28px}
}
</style>"""

LIMITS = ("Limits: one lab server, 28 days. We forecast the escalation of a campaign that has started, not when an "
          "attack begins. Nothing is known beyond 6 hours.")


def clock(seconds):
    m, s = divmod(max(0, int(seconds)), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m:02}:{s:02}"


def script(tab_title):
    """Keeps the browser tab's title, and ticks every element that carries `data-since` (epoch seconds)."""
    return (f"<script>clearInterval(window.__soc); window.__soc = setInterval(() => {{"
            f"if (document.title !== '{tab_title}') document.title = '{tab_title}';"
            "for (const e of document.querySelectorAll('[data-since]')) {"
            "const n = Math.max(0, Math.floor(Date.now() / 1000 - e.dataset.since)), h = Math.floor(n / 3600),"
            "t = [Math.floor(n / 60) % 60, n % 60].map(x => String(x).padStart(2, '0')).join(':');"
            "e.textContent = h ? h + ':' + t : t}}, 500)</script>")


def header(high, watch, quiet, badge):
    pills = (pill(f"{high:,} high" + (", act now" if high else ""), "act" if high else "quiet")
             + pill(f"{watch:,} to watch") + pill(f"{quiet:,} quiet", "quiet"))
    return top("On-call queue", pills, badge)


def headline(c):
    if c["compromise"]:
        return f"Possible compromise: a login from {c['net']} got through"
    return f"{c['net']} is heading to {risk.times(c['ratio'])} times the threshold within 6 hours"


def banner(c, since, new):
    kind = "Possible compromise" if c["compromise"] else "High severity"
    return block(
        f'<span class="dot"></span><div><p class="eyebrow">{"New · " if new else ""}{kind}, decision required</p>'
        f'<h1>{escape(headline(c))}</h1></div><div class="wait"><span class="num clock" data-since="{since:.0f}">'
        f'{clock(time.time() - since)}</span>waiting for a human decision</div>', "banner")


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
        f'<p class="eyebrow">Recommended by the agent, {checked}</p><h2>{escape(action_title)}</h2>{alert}'
        f"<p><b>Why.</b> {escape(why)} <b>Critic:</b> {escape(_sentence(incident['critic_note']))}</p>"
        f"<p><b>Risk if wrong.</b> {escape(_sentence(incident['risk']))} Re-evaluate after 6 hours, by a human: "
        f'nothing is forecast beyond that.</p><p class="small">{escape(small)}</p>', "rec")


def no_recommendation(failure):
    if failure and "cut off" in failure:  # the same request is not paid for twice (soc/observability.py)
        failure += (". Retry repeats this answer from the cache until the reply cap (SOC_MAX_OUTPUT_ORCHESTRATOR, "
                    "_CRITIC, _DRAFTER) is raised.")
    return block(
        '<p class="eyebrow">No recommendation</p><h2>The agents could not analyse this network</h2>'
        f"<p>{escape(failure or 'No answer yet.')}</p><p><b>Nothing is recommended.</b> Read the forecast and the "
        "evidence below, then choose a response or escalate.</p>", "rec none")


def nothing_runs():
    return note("Nothing is executed: your decision is only recorded.", "hint")


def alternative(c, choice, name, side_effect, off):
    if off:
        text = f"Not offered: {off}."
    elif choice == "monitor":
        text = ("Risk if wrong: " + (f"in the worst case about {c['q90']:,.0f} attempts arrive in the next 6 hours "
                                     "before anyone acts." if c["q90"] is not None else
                                     "nothing stops this source while you watch."))
    else:
        text = f"Risk if wrong: {side_effect.rstrip('.')}."
    return block(f"<h3>{escape(name)}</h3><p>{escape(text)}</p>", "alt")


def row(c, incident, new):
    what = ("possible compromise: a login got through" if c["compromise"]
            else f"heading to {risk.times(c['ratio'])} times the threshold within 6 hours")
    if incident:
        what += f" · agent recommends {incident['action'].replace('_', ' ')}"
    return block(f'<b class="num">{escape(c["net"])}</b><span>{"New · " if new else ""}{escape(what)}</span>', "line")


def figures(c):
    def figure(label, value, kind=""):
        shown = "–" if value is None else f"{value:,.0f}"
        return f'<div><span>{label}</span><b class="num {kind}">{shown}</b></div>'

    title = "Why now: the forecast" if c["forecast"] else "No forecast for this network: the login is the risk"
    return block(f'<p class="eyebrow">{title}</p><div class="figures">'
                 + figure("Last 6 h", c["last_6h"]) + figure("Next 6 h, median", c["median"], "amber")
                 + figure("Worst case (q90)", c["q90"], "amber") + figure("Threshold", c["threshold"]) + "</div>")


def chart(c):
    """Failed logins per hour: the last 24 h, then the forecast and its band, against the threshold's hourly pace."""
    seen = pd.DataFrame(c["history"][-24:], columns=["date", "value"]).assign(date=lambda d: pd.to_datetime(d.date))
    now, pace = seen.iloc[-1], c["threshold"] / 6
    x = alt.X("date:T", axis=None, scale=alt.Scale(nice=False))
    y = lambda col: alt.Y(f"{col}:Q", axis=None)
    layers = [alt.Chart(pd.DataFrame({"value": [pace]})).mark_rule(color=CHART["threshold"], strokeDash=[6, 4]).encode(y=y("value")),
              alt.Chart(pd.DataFrame({"date": [seen.date.iloc[0]], "value": [pace], "text": ["threshold, per hour"]}))
              .mark_text(color=CHART["threshold"], align="left", dx=4, dy=-9, fontSize=12).encode(x=x, y=y("value"), text="text:N")]
    end = now.value
    if c["forecast"]:
        f = pd.DataFrame(c["forecast"], columns=["date", "q10", "median", "q90"])
        f["date"] = pd.to_datetime(f.date)
        f = pd.concat([pd.DataFrame([{"date": now.date, "q10": now.value, "median": now.value, "q90": now.value}]), f],
                      ignore_index=True)  # the band fans out from the last hour seen
        end = f.date.iloc[-1]
        tip = [alt.Tooltip("date:T", format="%d %b %H:00", title="hour"), alt.Tooltip("median:Q", format=",.0f"),
               alt.Tooltip("q10:Q", format=",.0f"), alt.Tooltip("q90:Q", format=",.0f")]
        layers += [alt.Chart(f).mark_area(color=CHART["band"], opacity=0.75).encode(x=x, y=y("q10"), y2="q90:Q"),
                   alt.Chart(f).mark_line(color=CHART["median"], strokeDash=[7, 4], strokeWidth=2.5)
                   .encode(x=x, y=y("median"), tooltip=tip)]
    top = max([seen.value.max(), pace] + [r[3] for r in c["forecast"]]) * 1.08
    mark = pd.DataFrame({"date": [now.date], "text": ["now"], "value": [top]})
    layers += [alt.Chart(seen).mark_line(color=CHART["seen"], strokeWidth=2.5).encode(
                   x=x, y=y("value"), tooltip=[alt.Tooltip("date:T", format="%d %b %H:00", title="hour"),
                                               alt.Tooltip("value:Q", format=",.0f", title="failed logins")]),
               alt.Chart(mark).mark_rule(color="#6b7a93").encode(x=x),
               alt.Chart(mark).mark_text(color="#d5ddea", align="left", dx=7, dy=8, fontSize=12)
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
    facts, rows = c["facts"], []
    if c["pace"]:
        rows.append((f"x{risk.times(c['pace'])} in 2 h", "Attempts in the last 2 hours against the 2 hours before."))
    ips = facts["distinct_ips"]
    rows.append((risk.count(ips, "source"), "Distinct addresses in this network over 24 h"
                 + (": a distributed campaign." if ips >= 5 else ".")))
    known = c["known_logins"]
    if c["compromise"]:
        text = "A login got through after failed attempts: check it before anything else."
    elif known:
        text = "Logins from this network were accepted before: a block could lock out a real user."
    else:
        text = "No login from this network was ever accepted: a block cuts nobody we know."
    rows.append((risk.count(known, "known login"), text))
    body = "".join(f'<div class="fact"><b class="num">{escape(n)}</b><p>{escape(t)}</p></div>' for n, t in rows)
    return block(f'<p class="eyebrow">What stands out</p>{body}', "panel stands")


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
    return block(f'<p class="eyebrow">Can I trust this alert?</p><h3>{escape(title)}</h3>'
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
    return block(f'<p class="body"><b>This run.</b> {escape(text)}<br>{link}</p>', "panel")


def calm(title, text):
    return block(f"<h1>{escape(title)}</h1><p>{escape(text)}</p>", "panel calm")


def unreadable(error):
    return block('<span class="dot"></span><div><p class="eyebrow">This is not an all-clear</p>'
                 "<h1>The forecast could not be read, so this screen cannot tell whether a network is at risk</h1>"
                 f"<p>{escape(error)}</p></div>", "banner")


def decided(c, verdict, d):
    comment = f' · "{d["comment"]}"' if d.get("comment") else ""
    failed = f" Not stored in ClickHouse: {d['store_error']}" if d.get("store_error") else ""
    return block(f"<p><b>{escape(c['net'])}</b> · {escape(verdict + comment + failed)}</p>")


def limits():
    return note(LIMITS, "limits")
