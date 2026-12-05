"""The design language every view shares: colours, type, panels, pills, figures and chart colours.
app.py injects STYLE once; soc/oncall_view.py adds what only the on-call screen needs. Values in, markup out,
and every value is escaped: network names come from a log, and some sentences from a model."""
from html import escape

CHART = {"seen": "#ffffff", "median": "#9db8e8", "band": "#3b5b92", "threshold": "#e8a93a", "actual": "#e8a93a",
         "muted": "#aab6c8", "edge": "#22344f"}

STYLE = """<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=Space+Grotesk:wght@600;700&display=swap');
:root {
  --page:#0a1424; --panel:#14233b; --edge:#22344f; --light:#f5f7fa; --card:#ffffff; --ink:#0f1e36;
  --red:#c42b23; --amber:#e8a93a; --amber-ink:#8a5a00; --link:#1d4f91; --link-dark:#9cc4ff;
  --muted:#aab6c8; --muted-ink:#3d4a5f; --text:#f2f5fa; --well:#0d1930;
  --head:'Space Grotesk', system-ui, sans-serif; --body:'Inter', system-ui, sans-serif;
}
/* Shell */
.stApp {background:var(--page); font-family:var(--body)}
[data-testid="stHeader"] {background:transparent}
[data-testid="stDecoration"], [data-testid="stToolbarActions"], [data-testid="stAppDeployButton"],
[data-testid="stMainMenu"] {display:none}
.stApp .block-container {max-width:1304px; padding:.25rem 1.5rem 2rem}
@media (max-width:1400px) {.stApp .block-container {padding-top:3.5rem}}
.stApp p, .stApp li, .stApp label, .stApp input, .stApp textarea, .stApp button p, .stApp summary p,
.stApp [data-testid="stMarkdownContainer"], .stApp [data-testid="stCaptionContainer"],
.stApp [data-baseweb="select"] {font-family:var(--body)}
.stApp h1, .stApp h2, .stApp h3, .stApp h4 {font-family:var(--head); font-weight:700; letter-spacing:0}
.stApp [data-testid="stCaptionContainer"] {color:var(--muted)}

/* Our own blocks */
.aot, .aot * {box-sizing:border-box; font-family:var(--body)}
.aot {color:var(--text); font-size:15px; line-height:1.5}
.aot h1, .aot h2, .aot h3, .aot .num {font-family:var(--head); font-weight:700; margin:0; padding:0;
  letter-spacing:0; line-height:1.2; color:inherit}
.aot p {margin:0; font-size:inherit}
.aot .eyebrow {font-size:12px; font-weight:700; letter-spacing:.12em; text-transform:uppercase; color:var(--muted)}
.aot a {color:var(--link-dark); text-decoration:underline; font-weight:600}
.aot .muted {color:var(--muted); font-size:14px}
.top {display:flex; align-items:center; gap:12px; flex-wrap:wrap}
.top h2 {font-size:18px; margin-right:0}
.top.big h2 {font-size:28px}
.pill {border-radius:999px; padding:3px 12px; font-size:13px; font-weight:700; background:#1f3354; color:#fff;
  white-space:nowrap}
.pill.quiet {background:#17263f; color:var(--muted)}
.pill.act {background:var(--red)}
.pill.warn {background:transparent; color:var(--amber); box-shadow:inset 0 0 0 1px var(--amber)}
.badge {margin-left:auto; border:1px dashed #6b7a93; border-radius:6px; padding:3px 11px; font-size:13px}
.heading {margin-top:14px}
.heading h2 {font-size:26px; margin-top:4px}
.panel, [class*="st-key-panel-"] {background:var(--panel); border:1px solid var(--edge); border-radius:12px}
.panel {padding:20px 22px}
[class*="st-key-panel-"] {padding:22px 24px}
.panel h3, .lead h3 {font-size:22px; margin:10px 0 4px}
.panel .body {font-size:14px; line-height:1.45}
.figures {display:grid; grid-template-columns:repeat(4, 1fr); gap:12px; margin-top:12px}
.figures span {font-size:13px; color:var(--muted)}
.figures .num {display:block; font-size:30px}
.amber {color:var(--amber) !important}
.line {display:flex; gap:14px; align-items:baseline; flex-wrap:wrap}
.line .num {font-size:18px}
.line span {color:var(--muted); font-size:14px}
.steps {display:flex; gap:8px; align-items:center; flex-wrap:wrap; margin:10px 0 8px; color:var(--muted)}
.strip {border:1px solid var(--amber); border-left-width:6px; border-radius:8px; padding:10px 16px; font-size:14px}

/* Streamlit's widgets, on dark. One filled button per view: the decision. */
.stApp [data-testid="stBaseButton-secondary"], .stApp [data-testid="stPopoverButton"] {border-radius:8px;
  border:1.5px solid #8b97a8; background:transparent; color:var(--text)}
.stApp [data-testid="stBaseButton-secondary"]:hover, .stApp [data-testid="stPopoverButton"]:hover,
.stApp [data-testid="stBaseButton-secondary"]:focus-visible {background:#1f3354; color:var(--text);
  border-color:var(--text)}
.stApp [data-testid="stBaseButton-primary"] {border-radius:8px; border:1.5px solid var(--light);
  background:var(--light); color:var(--ink)}
.stApp [data-testid="stBaseButton-primary"]:hover, .stApp [data-testid="stBaseButton-primary"]:focus-visible {
  background:#dde4ee; border-color:#dde4ee; color:var(--ink)}
.stApp [data-testid="stBaseButton-secondary"]:disabled, .stApp [data-testid="stBaseButton-primary"]:disabled,
.stApp [data-testid="stPopoverButton"]:disabled {background:transparent; border-color:var(--edge); color:#6b7a93}
.stApp button p {font-weight:600}
.stApp button:focus-visible {outline:3px solid var(--link-dark); outline-offset:2px}
.stApp .st-key-queue [data-testid^="stBaseButton-"] {justify-content:flex-start; text-align:left;
  padding:10px 14px}
.stApp .st-key-queue [data-testid^="stBaseButton-"] p {font-weight:400}
.stApp .st-key-queue [data-testid="stBaseButton-primary"], .stApp [data-testid="stSidebar"]
[data-testid="stBaseButton-primary"] {background:#1f3354; color:var(--text); border-color:var(--text)}
.stApp .st-key-queue .stMarkdownBadge {background:var(--red) !important; color:#fff !important; border-radius:999px;
  font-weight:700}
.stApp [data-testid="stTab"] p {font-size:12px; font-weight:700; letter-spacing:.12em; text-transform:uppercase;
  color:var(--muted)}
.stApp [data-testid="stTab"][aria-selected="true"] p {color:var(--text)}
.stApp [data-testid="stTab"] > :last-child:not(:first-child) {background-color:var(--text)}
.stApp [data-testid="stExpander"] details {background:var(--panel); border:1px solid var(--edge); border-radius:12px}
.stApp [data-testid="stExpander"] summary {padding:18px 22px}
.stApp [data-testid="stExpander"] summary p {font-weight:600; font-size:15px}
.stApp [data-testid="stCode"] pre {background:var(--well); border:1px solid var(--edge); border-radius:8px}
.stApp [data-testid="stDataFrame"] {border:1px solid var(--edge); border-radius:8px; overflow:hidden}
.stApp [data-testid="stAlertContainer"] {background:var(--well); color:var(--text); border:1px solid var(--edge);
  border-left:6px solid var(--muted); border-radius:8px}
.stApp [data-testid="stAlertContainer"]:has([data-testid="stAlertContentError"]) {border-left-color:var(--red)}
.stApp [data-testid="stAlertContainer"]:has([data-testid="stAlertContentWarning"]) {border-left-color:var(--amber)}
.stApp [data-testid="stAlertContainer"] p {color:var(--text)}

/* Sidebar */
.stApp [data-testid="stSidebar"] {background:var(--panel); border-right:1px solid var(--edge)}
.stApp [data-testid="stSidebar"] [data-testid="stExpander"] details {background:var(--well)}
.stApp [data-testid="stSidebar"] [data-testid="stWidgetLabel"] p {font-size:12px; font-weight:700;
  letter-spacing:.12em; text-transform:uppercase; color:var(--muted)}

@media (max-width:760px) {
  .figures {grid-template-columns:repeat(2, 1fr)}
  .badge {margin-left:0}
}
</style>"""


def block(body, kind=""):
    return f'<div class="aot {kind}">{body}</div>'


def eyebrow(text):
    return block(f'<p class="eyebrow">{escape(text)}</p>')


def note(text, kind=""):
    return block(f"<p>{escape(text)}</p>", kind)


def pill(text, kind=""):
    """`kind`: "" (plain), "act" (red: needs a decision now), "warn" (amber outline), "quiet"."""
    return f'<span class="pill {kind}">{escape(str(text))}</span>'


def top(title, pills="", badge=None, kind=""):
    """A title, its pills (already markup, from `pill`) and a dashed badge on the right."""
    right = f'<span class="badge">{escape(badge)}</span>' if badge else ""
    return block(f"<h2>{escape(title)}</h2>{pills}{right}", f"top {kind}")


def heading(title, over=None):
    """A section title with its small label above."""
    label = f'<p class="eyebrow">{escape(over)}</p>' if over else ""
    return block(f"{label}<h2>{escape(title)}</h2>", "heading")


def lead(title, over=None, text=None):
    """A smaller title inside a panel: label, title, one line."""
    label = f'<p class="eyebrow">{escape(over)}</p>' if over else ""
    body = f"<p>{escape(text)}</p>" if text else ""
    return block(f"{label}<h3>{escape(title)}</h3>{body}", "lead")


def figures(items, over=None):
    """A row of figures. Each item: (label, value as text, optional kind such as "amber", optional hint)."""
    def one(label, value, kind="", hint=None):
        title = f' title="{escape(hint)}"' if hint else ""
        return f'<div{title}><span>{escape(label)}</span><b class="num {kind}">{escape(str(value))}</b></div>'

    label = f'<p class="eyebrow">{escape(over)}</p>' if over else ""
    return block(f'{label}<div class="figures">' + "".join(one(*i) for i in items) + "</div>")


def chart_theme(chart, height):
    """An Altair chart for a dark panel: no background, quiet axes. Draw it with `theme=None`."""
    return (chart.properties(height=height, background="transparent").configure_view(stroke=None)
            .configure_axis(labelColor=CHART["muted"], titleColor=CHART["muted"], gridColor=CHART["edge"],
                            domainColor=CHART["edge"], tickColor=CHART["edge"], labelFont="Inter", titleFont="Inter",
                            titleFontWeight="normal"))
