"""The design language every view shares: colours, type, panels, pills, figures and chart colours.
app.py injects STYLE once; soc/oncall_view.py adds what only the on-call screen needs. Values in, markup out,
and every value is escaped: network names come from a log, and some sentences from a model."""
import re
from html import escape

from soc import icons

CHART = {"seen": "#ffffff", "median": "#c4c4c4", "band": "#3a3a3a", "threshold": "#e8a93a", "actual": "#e8a93a",
         "muted": "#9a9a9a", "edge": "#1f1f1f", "font": "ServerMono, ui-monospace, Menlo, monospace"}

STYLE = """<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&display=swap');
@font-face {font-family:'ServerMono'; src:url('app/static/fonts/ServerMono-Regular.woff2') format('woff2');
  font-weight:400; font-style:normal; font-display:swap}
@font-face {font-family:'ServerMono'; src:url('app/static/fonts/ServerMono-RegularOblique.woff2') format('woff2');
  font-weight:400; font-style:oblique; font-display:swap}

/* ── 1. Tokens. Every view and component reads these; nothing else names a colour, a radius or a font. ── */
:root {
  --page:#0a0a0a; --text:#ededed; --dim:#b4b4b4; --muted:#9a9a9a; --faint:#666666;
  --panel:rgba(255,255,255,.028); --raise:rgba(255,255,255,.06); --well:rgba(0,0,0,.32);
  --edge:rgba(255,255,255,.09); --edge-2:rgba(255,255,255,.2); --tick:rgba(255,255,255,.38);
  --red:#c42b23; --red-hi:#ff6b63; --amber:#e8a93a; --link-dark:#ffffff; --light:#f0f0f0; --ink:#0a0a0a;
  --r:3px; --r-s:2px; --blur:blur(20px);
  --mono:'ServerMono', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  --body:'Inter', system-ui, sans-serif; --head:var(--mono);
  --ease:cubic-bezier(.2,.7,.2,1);
}

/* ── 2. Shell: black and dark greys with a faint dot grid. Colour is kept for meaning: red acts, amber warns. ── */
.stApp {font-family:var(--body); color:var(--text); background:
  radial-gradient(rgba(255,255,255,.055) 1px, transparent 1px) 0 0 / 24px 24px,
  radial-gradient(1200px 640px at 15% -20%, rgba(255,255,255,.045), transparent 65%), var(--page);
  background-attachment:fixed}
.stApp * {scrollbar-width:thin; scrollbar-color:rgba(255,255,255,.18) transparent}
.stApp ::selection {background:rgba(232,169,58,.35)}
[data-testid="stHeader"] {background:transparent}
[data-testid="stDecoration"], [data-testid="stToolbarActions"], [data-testid="stAppDeployButton"],
[data-testid="stMainMenu"] {display:none}
.stApp .block-container {max-width:1304px; padding:.25rem 1.5rem 2rem}
@media (max-width:760px) {.stApp .block-container {padding-top:3.5rem}}  /* room for the menu button */

/* ── 3. Type: mono for what is scanned (names, figures, labels, controls), Inter for sentences.
   The mono has one weight, so hierarchy is size, colour and case, never a faked bold. ── */
.stApp p, .stApp li, .stApp label, .stApp input, .stApp textarea, .stApp summary p,
.stApp [data-testid="stMarkdownContainer"], .stApp [data-testid="stCaptionContainer"] {font-family:var(--body)}
.stApp h1, .stApp h2, .stApp h3, .stApp h4, .aot h1, .aot h2, .aot h3, .aot .num, .stApp button p,
.stApp [data-testid="stTab"] p, .stApp [data-baseweb="select"], .stApp code, .stApp pre,
.stApp [data-testid="stSidebar"] [data-testid="stWidgetLabel"] p {font-family:var(--mono); font-weight:400;
  font-synthesis:none; letter-spacing:0; font-variant-numeric:tabular-nums}
.stApp [data-testid="stCaptionContainer"] {color:var(--muted)}
.aot, .aot * {box-sizing:border-box}
.aot {color:var(--text); font-family:var(--body); font-size:15px; line-height:1.5}
.aot h1, .aot h2, .aot h3, .aot .num {margin:0; padding:0; line-height:1.25; color:inherit}
.aot p {margin:0; font-size:inherit}
.aot a {color:var(--link-dark); text-decoration:underline; text-underline-offset:3px; font-weight:500}
.aot .muted {color:var(--muted); font-size:14px}
.amber {color:var(--amber) !important}

/* ── 4. Components ── */
/* Label: the small caption over a block, a figure or a field */
.aot .eyebrow, .figures span, .stApp [data-testid="stTab"] p,
.stApp [data-testid="stSidebar"] [data-testid="stWidgetLabel"] p {font-family:var(--mono); font-size:11px;
  font-weight:400; letter-spacing:.09em; text-transform:uppercase; color:var(--muted)}

/* Surface: one glass panel for every box. Hairline, corner ticks, blur of the grid behind. */
.panel, [class*="st-key-panel-"], [class*="st-key-row-"], .st-key-hero, .stApp [data-testid="stExpander"] details {
  position:relative; background:var(--panel); border:1px solid var(--edge); border-radius:var(--r);
  -webkit-backdrop-filter:var(--blur); backdrop-filter:var(--blur)}
.panel::before, [class*="st-key-panel-"]::before, .st-key-hero::before {content:""; position:absolute; inset:-1px;
  pointer-events:none; --t:var(--tick); background:
  linear-gradient(var(--t), var(--t)) 0 0 / 9px 1px, linear-gradient(var(--t), var(--t)) 0 0 / 1px 9px,
  linear-gradient(var(--t), var(--t)) 100% 0 / 9px 1px, linear-gradient(var(--t), var(--t)) 100% 0 / 1px 9px,
  linear-gradient(var(--t), var(--t)) 0 100% / 9px 1px, linear-gradient(var(--t), var(--t)) 0 100% / 1px 9px,
  linear-gradient(var(--t), var(--t)) 100% 100% / 9px 1px, linear-gradient(var(--t), var(--t)) 100% 100% / 1px 9px;
  background-repeat:no-repeat}
.panel {padding:20px 22px}
[class*="st-key-panel-"] {padding:22px 24px}
[class*="st-key-row-"] {padding:10px 18px}
.panel h3, .lead h3 {font-size:19px; margin:10px 0 4px}
.panel .body {font-size:14px; line-height:1.5}

/* Icon: a mask, so it takes the colour and the size of the text it sits in (soc/icons.py) */
.ico {display:inline-block; width:1.25em; height:1.25em; flex:none; vertical-align:-.28em; margin-right:.55em;
  background:currentColor; -webkit-mask:var(--i) center / contain no-repeat; mask:var(--i) center / contain no-repeat}
.stApp button p::before, .stApp button p::after {display:inline-block; width:1.25em; height:1.25em;
  vertical-align:-.28em; background:currentColor; -webkit-mask:var(--i) center / contain no-repeat;
  mask:var(--i) center / contain no-repeat}

/* Emphasis: three levels. Bright (--text, amber, red) is for what a decision turns on; --dim is for sentences
   that explain it; --muted and --faint are for context. A figure is dimmed with `dim`, raised with `hot`. */
.aot .num.dim {color:var(--muted)}
.aot .num.hot {color:var(--red-hi); text-shadow:0 0 18px rgba(255,107,99,.45)}
.panel .body, .lead p {color:var(--dim)}
.stApp [data-testid="stMain"] [data-testid="stMarkdownContainer"] li {color:var(--dim)}

/* Modal: the same surface, in front. Forms too long for the sidebar open here. */
.stDialog {background:rgba(0,0,0,.66); -webkit-backdrop-filter:blur(6px); backdrop-filter:blur(6px)}
.stDialog [role="dialog"] {background:#141414; color:var(--text); border:1px solid var(--edge-2);
  border-radius:var(--r); box-shadow:0 0 0 4px rgba(255,255,255,.03), 0 40px 80px -30px #000;
  font-family:var(--body); animation:rise .22s var(--ease)}
.stDialog [role="dialog"] h1, .stDialog [role="dialog"] h2, .stDialog [role="dialog"] [data-testid="stDialogHeader"],
.stDialog [role="dialog"] [data-testid="stHeading"] {font-family:var(--mono); font-weight:400; font-size:13px;
  letter-spacing:.12em; text-transform:uppercase; color:var(--text)}
.stDialog [data-testid="stWidgetLabel"] p {font-family:var(--mono); font-size:11px; letter-spacing:.09em;
  text-transform:uppercase; color:var(--muted)}
.stDialog .st-key-dialog-actions, .stDialog .st-key-demo-actions {padding-top:14px; border-top:1px solid var(--edge)}
.stDialog [data-testid^="stBaseButton-"] {min-height:40px}

/* Tag: a state in one or two words */
.pill {display:inline-flex; align-items:center; gap:6px; border-radius:var(--r-s); padding:3px 8px;
  font-family:var(--mono); font-size:11px; font-weight:400; letter-spacing:.07em; text-transform:uppercase;
  line-height:1.4; white-space:nowrap; color:var(--text); background:var(--raise);
  box-shadow:inset 0 0 0 1px var(--edge)}
.pill.quiet {background:transparent; color:var(--muted)}
.pill.act {background:var(--red); color:#fff; box-shadow:none}
.pill.warn {background:rgba(232,169,58,.08); color:var(--amber); box-shadow:inset 0 0 0 1px rgba(232,169,58,.45)}
.chip {font-family:var(--mono); font-size:11px; letter-spacing:.09em; text-transform:uppercase; color:var(--amber);
  margin-right:8px; white-space:nowrap}
.chip::before {content:"[ "} .chip::after {content:" ]"}
.badge {margin-left:auto; font-family:var(--mono); font-size:11px; letter-spacing:.07em; text-transform:uppercase;
  color:var(--muted); border:1px solid var(--edge); border-radius:var(--r-s); padding:3px 9px; line-height:1.4}

/* Title bar, headings, figures, lines */
.top {display:flex; align-items:center; gap:10px; flex-wrap:wrap; padding-bottom:12px;
  border-bottom:1px solid var(--edge)}
.top h2 {font-size:13px; letter-spacing:.12em; text-transform:uppercase; margin-right:6px}
.top h2 .ico {color:var(--amber); font-size:15px}
.top.big {border:0; padding:0}
.top.big h2 {font-size:26px; letter-spacing:0; text-transform:none}
.heading {margin-top:14px}
.heading h2 {font-size:22px; margin-top:4px}
.figures {display:grid; grid-template-columns:repeat(4, 1fr); gap:12px; margin-top:12px}
.figures .num {display:block; font-size:27px; margin-top:2px}
.line {display:flex; gap:14px; align-items:baseline; flex-wrap:wrap}
.line .num {font-size:15px}
.line span {color:var(--muted); font-size:14px}
.steps {display:flex; gap:8px; align-items:center; flex-wrap:wrap; margin:10px 0 8px; color:var(--faint)}
.strip {border:1px solid rgba(232,169,58,.4); border-radius:var(--r); padding:10px 16px; font-size:14px;
  background:rgba(232,169,58,.05); -webkit-backdrop-filter:var(--blur); backdrop-filter:var(--blur)}
.strip b {font-family:var(--mono); font-weight:400; font-size:12px; letter-spacing:.08em; color:var(--amber)}

/* Button: outline by default, one filled button per view (the decision) */
.stApp [data-testid^="stBaseButton-"], .stApp [data-testid="stPopoverButton"] {border-radius:var(--r-s);
  transition:background .14s var(--ease), border-color .14s var(--ease), color .14s var(--ease), transform .08s}
.stApp [data-testid^="stBaseButton-"]:active:not(:disabled) {transform:translateY(1px)}
.stApp button p {font-size:12px; letter-spacing:.08em; text-transform:uppercase}
.stApp [data-testid="stBaseButton-secondary"], .stApp [data-testid="stPopoverButton"] {
  border:1px solid var(--edge-2); background:rgba(255,255,255,.03); color:var(--text)}
.stApp [data-testid="stBaseButton-secondary"]:hover, .stApp [data-testid="stPopoverButton"]:hover,
.stApp [data-testid="stBaseButton-secondary"]:focus-visible {background:var(--raise); color:var(--text);
  border-color:rgba(255,255,255,.5)}
.stApp [data-testid="stBaseButton-primary"] {border:1px solid var(--light); background:var(--light); color:var(--ink)}
.stApp [data-testid="stBaseButton-primary"]:hover, .stApp [data-testid="stBaseButton-primary"]:focus-visible {
  background:#fff; border-color:#fff; color:var(--ink)}
.stApp [data-testid="stBaseButton-secondary"]:disabled, .stApp [data-testid="stBaseButton-primary"]:disabled,
.stApp [data-testid="stPopoverButton"]:disabled {background:transparent; border-color:var(--edge); color:var(--faint)}
.stApp button:focus-visible {outline:2px solid var(--link-dark); outline-offset:2px}

/* Queue (agent replay): rows are buttons, the open one is raised */
.stApp .st-key-queue [data-testid^="stBaseButton-"] {justify-content:flex-start; text-align:left; padding:10px 14px}
.stApp .st-key-queue [data-testid^="stBaseButton-"] > div {width:100%; justify-content:flex-start}
.stApp .st-key-queue [data-testid^="stBaseButton-"] div {text-align:left}
.stApp .st-key-queue [data-testid^="stBaseButton-"] p {font-size:13px; letter-spacing:0; text-transform:none;
  line-height:1.6}
.stApp .st-key-queue [data-testid="stBaseButton-primary"], .stApp [data-testid="stSidebar"]
[data-testid="stBaseButton-primary"] {background:var(--raise); color:var(--text); border-color:rgba(255,255,255,.55)}
.stApp .st-key-queue [data-testid="stBaseButton-primary"] {box-shadow:inset 2px 0 0 var(--amber)}
.stApp .st-key-queue .stMarkdownBadge {background:var(--red) !important; color:#fff !important;
  border-radius:var(--r-s); font-weight:400}

/* Field: text input and select */
.stApp [data-testid="stSelectbox"] .react-aria-ComboBox > div, .stApp [data-testid="stTextInput"] [role="group"],
.stApp [data-testid="stTextInput"] [data-testid="stTextInputRootElement"] {background:var(--well);
  border:1px solid var(--edge-2); border-radius:var(--r-s); min-height:36px; box-shadow:none;
  transition:border-color .14s var(--ease)}
.stApp [data-testid="stSelectbox"] .react-aria-ComboBox > div:hover {border-color:rgba(255,255,255,.4)}
.stApp [data-testid="stSelectbox"] .react-aria-ComboBox > div:focus-within,
.stApp [data-testid="stTextInput"] [role="group"]:focus-within,
.stApp [data-testid="stTextInput"] [data-testid="stTextInputRootElement"]:focus-within {border-color:var(--amber)}
.stApp [data-testid="stSelectbox"] input {font-family:var(--mono); font-size:13px; background:transparent}
.stApp [data-testid="stTextInput"] input {background:transparent; font-size:14px}
[role="listbox"] {background:rgba(18,18,18,.96) !important; border:1px solid var(--edge-2); border-radius:var(--r);
  -webkit-backdrop-filter:var(--blur); backdrop-filter:var(--blur); padding:4px}
[role="listbox"] [role="option"] {font-family:var(--mono); font-size:12px; border-radius:var(--r-s);
  color:var(--muted); padding:7px 10px}
[role="listbox"] [role="option"][data-focused], [role="listbox"] [role="option"]:hover,
[role="listbox"] [role="option"][aria-selected="true"] {background:var(--raise) !important; color:var(--text);
  box-shadow:inset 2px 0 0 var(--amber)}

/* Slider: a hairline track, a square amber thumb, the value in mono */
.stApp [data-testid="stSlider"] [data-testid="stSliderThumbValue"] p {font-family:var(--mono); font-size:11px;
  color:var(--amber)}
.stApp [data-testid="stSlider"] [data-testid="stSliderTickBar"] p {font-family:var(--mono); font-size:10px;
  color:var(--faint)}
.stApp [data-testid="stSlider"] div:has(> div > input[type="range"]) {width:10px; height:10px; border-radius:1px;
  background:var(--amber); box-shadow:0 0 0 3px rgba(232,169,58,.18); transition:box-shadow .14s var(--ease)}
.stApp [data-testid="stSlider"] div:has(> div > input[type="range"]):hover,
.stApp [data-testid="stSlider"] div:has(> div > input[type="range"]:focus-visible) {
  box-shadow:0 0 0 5px rgba(232,169,58,.25), 0 0 12px rgba(232,169,58,.7)}

/* Checkbox: a sentence, so sentence case; the box is square */
.stApp [data-testid="stCheckbox"] [data-testid="stWidgetLabel"] p, .stApp [data-testid="stSidebar"]
[data-testid="stCheckbox"] [data-testid="stWidgetLabel"] p {font-family:var(--body); font-size:13px; line-height:1.45;
  letter-spacing:0; text-transform:none; color:var(--text)}
.stApp [data-testid="stCheckbox"] label > span:first-child, .stApp [data-testid="stCheckbox"] label > div:first-child {
  border-radius:var(--r-s)}

/* Streamlit's own blocks, on the same surface */
.stApp [data-testid="stTab"][aria-selected="true"] p {color:var(--text)}
.stApp [data-testid="stTab"] > :last-child:not(:first-child) {background-color:var(--amber)}
.stApp [data-testid="stExpander"] summary {padding:16px 20px}
.stApp [data-testid="stExpander"] summary p {font-weight:500; font-size:14px}
.stApp [data-testid="stExpander"] summary:hover {background:rgba(255,255,255,.03)}
.stApp [data-testid="stCode"] pre {background:var(--well); border:1px solid var(--edge); border-radius:var(--r)}
.stApp [data-testid="stDataFrame"] {border:1px solid var(--edge); border-radius:var(--r); overflow:hidden}
.stApp [data-testid="stAlertContainer"] {--tone:var(--muted); background:var(--well); color:var(--text);
  border:1px solid var(--edge); border-radius:var(--r); box-shadow:inset 2px 0 0 var(--tone)}
.stApp [data-testid="stAlertContainer"]:has([data-testid="stAlertContentError"]) {--tone:var(--red-hi)}
.stApp [data-testid="stAlertContainer"]:has([data-testid="stAlertContentWarning"]) {--tone:var(--amber)}
.stApp [data-testid="stAlertContainer"] p {color:var(--text)}
[data-testid="stToast"] {background:rgba(18,18,18,.94); color:var(--text); border:1px solid var(--edge-2);
  border-radius:var(--r); -webkit-backdrop-filter:var(--blur); backdrop-filter:var(--blur);
  box-shadow:inset 2px 0 0 var(--amber); animation:rise .24s var(--ease)}

/* Status: one line per thing going on. The led says whether to look, the value is in mono. */
.status {padding:14px 2px 16px; border-bottom:1px solid var(--edge)}
.status .eyebrow {margin-bottom:8px}
.stat {display:flex; align-items:center; gap:10px; padding:5px 0; font-size:12px; color:var(--muted)}
.stat span {flex:1; min-width:0; white-space:nowrap}
.stat .num {font-size:12px; color:var(--text); text-align:right; overflow:hidden; text-overflow:ellipsis;
  white-space:nowrap; max-width:62%}
.led {width:6px; height:6px; flex:none; border-radius:1px; background:var(--faint)}
.stat.off .num {color:var(--muted)}
.stat.on .led {background:var(--text)}
.stat.act .led {background:var(--red-hi); box-shadow:0 0 8px 1px rgba(255,107,99,.8)}
.stat.act .num {color:var(--red-hi)}
.stat.live .led {background:var(--amber); box-shadow:0 0 8px 1px rgba(232,169,58,.8)}
.stat.live .num {--lo:rgba(232,169,58,.75); --hi:#ffe2a6; background:linear-gradient(100deg, var(--lo) 42%,
  var(--hi) 50%, var(--lo) 58%) 120% 0 / 300% 100% no-repeat, var(--lo); -webkit-background-clip:text;
  background-clip:text; -webkit-text-fill-color:transparent; animation:shimmer 2.2s linear infinite}
.meter {height:2px; margin:4px 0 0 16px; background:var(--edge)}
.meter i {display:block; height:100%; background:var(--amber); box-shadow:0 0 8px rgba(232,169,58,.6);
  transition:width .4s var(--ease)}

/* Sidebar forms: a header per group, a note under the control it explains, a foot for the whole rail */
.section {display:flex; align-items:center; justify-content:space-between; padding-top:6px}
.inset {background:var(--well); box-shadow:inset 2px 0 0 var(--edge-2); border-radius:var(--r-s); padding:8px 10px;
  font-size:12px; line-height:1.5; color:var(--muted)}
.kv {display:grid; grid-template-columns:1fr auto; gap:4px 12px; font-size:12px; color:var(--muted)}
.kv .num {font-size:12px; color:var(--text); text-align:right}
.railnote {padding-top:14px; border-top:1px solid var(--edge); font-size:11px; line-height:1.5; color:var(--faint)}
.railnote p {display:flex; gap:8px; margin-top:6px}
.railnote .ico {margin:.15em 0 0; font-size:12px}
.stApp [data-testid="stSidebar"] button p {font-size:11px; letter-spacing:.06em; white-space:nowrap}
/* A one-line button: icon and text are centred on each other and in the button, not set on a text baseline */
.stApp [data-testid="stSidebar"] button p, .stApp [class*="st-key-approve-"] button p,
.stApp [class*="st-key-focus-"] button p, .stApp [data-testid="stPopoverButton"] p,
.stApp [class*="st-key-True-"] button p, .stApp [class*="st-key-False-"] button p,
.stDialog [data-testid^="stBaseButton-"] p {display:flex; align-items:center; justify-content:center; line-height:1}
.stApp [data-testid="stSidebar"] [data-testid^="stBaseButton-"] {min-height:36px; padding:0 10px}
.stApp [data-testid="stSidebar"] [data-testid="stBaseButton-primary"]:not(:disabled) {background:var(--light);
  color:var(--ink); border-color:var(--light)}
.st-key-replay-run [data-testid="stColumn"]:nth-child(1) button p::before,
.st-key-oncall-run [data-testid="stColumn"]:nth-child(1) button p::before {content:""; --i:var(--ico-play);
  margin-right:.5em}
.st-key-replay-run [data-testid="stColumn"]:nth-child(2) button p::before,
.st-key-oncall-run [data-testid="stColumn"]:nth-child(2) button p::before {content:""; --i:var(--ico-square);
  margin-right:.5em}
.st-key-demo-actions [data-testid="stColumn"]:nth-child(1) button p::before {content:""; --i:var(--ico-flask-conical);
  margin-right:.5em}
.st-key-demo-actions [data-testid="stColumn"]:nth-child(2) button p::before {content:""; --i:var(--ico-rotate-ccw);
  margin-right:.5em}
.st-key-replay-run [data-testid="stColumn"]:nth-child(2) button:not(:disabled),
.st-key-oncall-run [data-testid="stColumn"]:nth-child(2) button:not(:disabled) {border-color:rgba(255,107,99,.6);
  color:var(--red-hi)}
.st-key-demo-confirm {border:1px solid rgba(232,169,58,.45); background:rgba(232,169,58,.05);
  border-radius:var(--r-s); padding:8px 10px}

/* Sidebar: the console's rail, a fixed part of the app. Brand, then the views as a nav list, then the controls of
   the open view. It cannot be closed on a desktop; on a phone it covers the page, so it keeps its close button. */
@media (min-width:761px) {.stApp [data-testid="stSidebarHeader"] {display:none}}
.stApp [data-testid="stSidebar"] {background:rgba(10,10,10,.8); border-right:1px solid var(--edge);
  -webkit-backdrop-filter:blur(24px); backdrop-filter:blur(24px)}
.stApp [data-testid="stSidebarHeader"] {height:0; min-height:0; padding:0; position:relative; z-index:2}
.stApp [data-testid="stSidebarHeader"] > :last-child {position:absolute; top:18px; right:12px}
.stApp [data-testid="stSidebarUserContent"] {padding:18px 16px 24px}
.brand {display:flex; align-items:center; gap:10px; padding:2px 2px 16px; border-bottom:1px solid var(--edge)}
@media (max-width:760px) {.brand {padding-right:34px}}
.brand .ico {font-size:18px; margin:0; color:var(--amber)}
.brand .num {display:block; font-size:13px; letter-spacing:.12em; text-transform:uppercase}
.brand span {display:block; font-family:var(--mono); font-size:10px; letter-spacing:.09em; text-transform:uppercase;
  color:var(--faint)}
.stApp [data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] {gap:2px; width:100%}
.stApp [data-testid="stSidebar"] [data-testid="stRadio"], .stApp [data-testid="stSidebar"] [data-testid="stRadio"] > div,
.stApp [data-testid="stSidebar"] .st-key-view {width:100%}
.stApp [data-testid="stSidebar"] [data-testid="stRadioGroup"] > div {width:100%}
.stApp [data-testid="stSidebar"] [data-testid="stRadio"] label[data-testid="stRadioOption"] {width:100%; margin:0;
  padding:9px 12px; border-radius:var(--r-s); box-shadow:inset 2px 0 0 transparent; color:var(--muted);
  cursor:pointer; transition:background .14s var(--ease), color .14s var(--ease)}
.stApp [data-testid="stSidebar"] [data-testid="stRadio"] label[data-testid="stRadioOption"] > div > div:first-child {display:none}
.stApp [data-testid="stSidebar"] [data-testid="stRadio"] label[data-testid="stRadioOption"] p {font-family:var(--mono);
  font-size:12px; letter-spacing:.08em; text-transform:uppercase; color:inherit}
.stApp [data-testid="stSidebar"] [data-testid="stRadio"] label[data-testid="stRadioOption"] p::before {content:"";
  display:inline-block; width:1.3em; height:1.3em; vertical-align:-.3em; margin-right:.8em; background:currentColor;
  -webkit-mask:var(--i) center / contain no-repeat; mask:var(--i) center / contain no-repeat}
.stApp [data-testid="stSidebar"] [data-testid="stRadio"] label[data-testid="stRadioOption"]:hover {
  background:rgba(255,255,255,.04); color:var(--text)}
.stApp [data-testid="stSidebar"] [data-testid="stRadio"] label[data-testid="stRadioOption"][data-selected="true"] {
  background:var(--raise); color:var(--text); box-shadow:inset 2px 0 0 var(--amber)}
.stApp [data-testid="stSidebar"] [data-testid="stRadio"] label[data-testid="stRadioOption"]:has(input:focus-visible) {
  outline:2px solid var(--link-dark); outline-offset:1px}
.stApp [data-testid="stSidebar"] .st-key-view [data-testid="stRadioGroup"] > div:nth-child(1) {--i:var(--ico-radar)}
.stApp [data-testid="stSidebar"] .st-key-view [data-testid="stRadioGroup"] > div:nth-child(2) {--i:var(--ico-history)}
.stApp [data-testid="stSidebar"] .st-key-view {padding-bottom:14px; border-bottom:1px solid var(--edge)}
.stApp [data-testid="stSidebar"] [data-testid="stExpander"] details {background:var(--well)}
.stApp [data-testid="stSidebar"] [data-testid="stExpander"] summary {padding:12px 14px}
.stApp [data-testid="stSidebar"] [data-testid="stExpander"] summary p {font-family:var(--mono); font-size:12px;
  font-weight:400; letter-spacing:.08em; text-transform:uppercase}
.stApp [data-testid="stSidebar"] [data-testid="stCaptionContainer"] p {font-size:12px; line-height:1.5;
  color:var(--faint)}
.stApp [data-testid="stSidebar"] [data-testid="stWidgetLabel"] p {text-wrap:balance}

/* ── 5. Motion. It points at four things only: waiting, new, changed, working. One loop per screen. ── */
/* Shimmer: a band of light that crosses a line of text, then rests. `--lo` is the text's resting colour and
   `--hi` the light. On the one headline that waits for a human, and on what is being worked on right now. */
@keyframes shimmer {0% {background-position:120% 0} 55%, 100% {background-position:-20% 0}}
.shimmer, .banner h1, .pill.live, .stApp [data-testid="stSpinner"] p {--lo:rgba(255,255,255,.8); --hi:#fff;
  background:linear-gradient(100deg, var(--lo) 42%, var(--hi) 50%, var(--lo) 58%) 120% 0 / 300% 100% no-repeat,
  var(--lo); -webkit-background-clip:text; background-clip:text; -webkit-text-fill-color:transparent;
  animation:shimmer 4.5s linear infinite}
.pill.live, .chip, .stApp [data-testid="stSpinner"] p {--lo:rgba(232,169,58,.7); --hi:#ffe2a6; animation-duration:2.2s}
.shimmer, .chip {background:linear-gradient(100deg, var(--lo) 42%, var(--hi) 50%, var(--lo) 58%) 120% 0 / 300% 100%
  no-repeat, var(--lo); -webkit-background-clip:text; background-clip:text; -webkit-text-fill-color:transparent;
  animation:shimmer 2.2s linear infinite}

/* Glow: light that leaks from the few things that carry colour. Small radius, low alpha; never on plain text. */
.pill.act {box-shadow:0 0 16px -3px rgba(229,72,62,.7)}
.aot .num.amber {text-shadow:0 0 20px rgba(232,169,58,.4)}
.brand .ico, .top h2 .ico {filter:drop-shadow(0 0 6px rgba(232,169,58,.55))}
.stApp [data-testid="stSidebar"] [data-testid="stRadio"] label[data-testid="stRadioOption"][data-selected="true"] {
  box-shadow:inset 2px 0 0 var(--amber), inset 14px 0 16px -14px rgba(232,169,58,.55)}
.stApp .st-key-queue [data-testid="stBaseButton-primary"] {
  box-shadow:inset 2px 0 0 var(--amber), inset 14px 0 16px -14px rgba(232,169,58,.55)}
.stApp [data-testid="stTab"] > :last-child:not(:first-child) {box-shadow:0 0 10px rgba(232,169,58,.7)}
/* The filled button: a faint halo, and one sheen that crosses it on hover */
@keyframes sheen {from {background-position:130% 0} to {background-position:-30% 0}}
.stApp [data-testid="stMain"] [data-testid="stBaseButton-primary"]:not(:disabled) {
  box-shadow:0 0 26px -8px rgba(255,255,255,.45);
  background-image:linear-gradient(100deg, transparent 42%, #fff 50%, transparent 58%); background-size:300% 100%;
  background-position:130% 0; background-repeat:no-repeat}
.stApp [data-testid="stMain"] [data-testid="stBaseButton-primary"]:not(:disabled):hover {
  box-shadow:0 0 30px -6px rgba(255,255,255,.6); animation:sheen .8s var(--ease)}
.stApp [data-testid="stMain"] .st-key-queue [data-testid="stBaseButton-primary"]:not(:disabled) {
  background-image:none; animation:none;
  box-shadow:inset 2px 0 0 var(--amber), inset 14px 0 16px -14px rgba(232,169,58,.55)}

.pill.live {box-shadow:inset 0 0 0 1px rgba(232,169,58,.45)}
@keyframes rise {from {opacity:0; transform:translateY(6px)}}
@keyframes sweep {0%, 100% {box-shadow:0 0 0 0 rgba(232,169,58,0)} 50% {box-shadow:0 0 0 2px rgba(232,169,58,.75)}}
@keyframes flash {0% {background:rgba(232,169,58,.5); box-shadow:0 0 0 4px rgba(232,169,58,.5)}
  100% {background:transparent; box-shadow:0 0 0 4px transparent}}
.flash {animation:flash 1.4s ease-out; border-radius:var(--r-s)}
.st-key-hero, [class*="st-key-panel-"] {animation:rise .28s var(--ease) backwards}
[class*="st-key-row-new-"] {animation:sweep 1.3s ease-in-out 3; border-color:rgba(232,169,58,.45)}

@media (max-width:760px) {
  .figures {grid-template-columns:repeat(2, 1fr)}
  .badge {margin-left:0}
}
@media (prefers-reduced-motion:reduce) {.stApp *, .stApp *::before {transition:none !important;
  animation:none !important}}
</style>""".replace("/* ── 1.", icons.css() + "\n/* ── 1.", 1)
# A modal is drawn outside `.stApp`: every rule written for the app also holds inside a modal.
STYLE = re.sub(r"\.stApp (?=[^{])", ":is(.stApp, .stDialog) ", STYLE)


def brand(name, role):
    """The top of the sidebar: the console's name and what it is for."""
    return block(f'{icon("radar")}<div><b class="num">{escape(name)}</b><span>{escape(role)}</span></div>', "brand")


def section(text, ico=None):
    """The header of a group of controls in the sidebar: icon, label, hairline."""
    return block(label(text, ico), "section")


def inset(text):
    """Help for the control just above it: a quiet note set into the rail."""
    return block(f"<p>{escape(text)}</p>", "inset")


def kv(pairs):
    """A short list of name and value, the values in mono: (name, value as text)."""
    return block("".join(f"<span>{escape(str(k))}</span><b class=\"num\">{escape(str(v))}</b>" for k, v in pairs), "kv")


def status(title, rows, meter=None):
    """What is going on, one line each: (led, label, value, hint). led: "act" red, "live" amber and moving, "on",
    "off". `meter`: (label, used, budget) drawn as a thin bar. A value that changes is washed amber (see `watch`)."""
    def one(led, name, value, hint=""):
        return (f'<div class="stat {led}" title="{escape(hint)}"><i class="led"></i><span>{escape(name)}</span>'
                f'<b class="num"{watch("status/" + name)}>{escape(str(value))}</b></div>')

    bar = ""
    if meter:
        name, used, budget = meter
        share = min(1, used / budget) if budget else 1
        bar = (f'<div class="stat {"act" if share >= 1 else "on" if used else "off"}"><i class="led"></i>'
               f'<span>{escape(name)}</span><b class="num">{used / 1000:.1f}k / {budget / 1000:.0f}k</b></div>'
               f'<div class="meter"><i style="width:{share:.0%}"></i></div>')
    return block(label(title, "radar") + "".join(one(*r) for r in rows) + bar, "status")


def rail_note(lines):
    """The foot of the sidebar: what this console is running on. Each line: (icon, text)."""
    return block("".join(f"<p>{icon(i)}{escape(t)}</p>" for i, t in lines), "railnote")


def block(body, kind=""):
    return f'<div class="aot {kind}">{body}</div>'


def icon(name):
    """One of soc/icons.py, as markup. It takes the colour and the size of the text around it."""
    return f'<i class="ico ico-{name}"></i>' if name else ""


def label(text, ico=None):
    """The small caption over a block, with its icon."""
    return f'<p class="eyebrow">{icon(ico)}{escape(text)}</p>' if text else ""


def eyebrow(text, ico=None):
    return block(label(text, ico))


def note(text, kind=""):
    return block(f"<p>{escape(text)}</p>", kind)


def pill(text, kind="", flash=None):
    """`kind`: "" (plain), "act" (red: needs a decision now), "warn" (amber outline), "quiet"; add " live" for a
    shimmer across its text (something is working). `flash`: see `watch`."""
    return f'<span class="pill {kind}"{watch(flash)}>{escape(str(text))}</span>'


def watch(key):
    """Marks a value so `script` washes it amber when it changes between two refreshes. `key` names the value, and
    should carry what it belongs to (a network), so that showing another network is not a change."""
    return f' data-flash="{escape(str(key))}"' if key else ""


def chip(text):
    """A bracketed mono marker in front of a line: [ NEW ]."""
    return f'<span class="chip">{escape(text)}</span>'


def script(tab_title=None):
    """One ticking script per page: keeps the tab's title, counts up every `data-since` (epoch seconds), and adds
    `.flash` for a moment to every `data-flash` value that differs from the last one seen under the same key."""
    title = f"if (document.title !== '{tab_title}') document.title = '{tab_title}';" if tab_title else ""
    return ("<script>clearInterval(window.__soc); window.__socSeen = window.__socSeen || {};"
            "window.__soc = setInterval(() => {" + title +
            "for (const e of document.querySelectorAll('[data-since]')) {"
            "const n = Math.max(0, Math.floor(Date.now() / 1000 - e.dataset.since)), h = Math.floor(n / 3600),"
            "t = [Math.floor(n / 60) % 60, n % 60].map(x => String(x).padStart(2, '0')).join(':');"
            "e.textContent = h ? h + ':' + t : t}"
            "for (const e of document.querySelectorAll('[data-flash]')) {"
            "const k = e.dataset.flash, v = e.textContent, s = window.__socSeen;"
            "if (k in s && s[k] !== v) {e.classList.remove('flash'); void e.offsetWidth; e.classList.add('flash')}"
            "s[k] = v}}, 500)</script>")


def top(title, pills="", badge=None, kind="", ico=None):
    """A title with its icon, its pills (already markup, from `pill`) and a badge on the right."""
    right = f'<span class="badge">{escape(badge)}</span>' if badge else ""
    return block(f"<h2>{icon(ico)}{escape(title)}</h2>{pills}{right}", f"top {kind}")


def heading(title, over=None, ico=None):
    """A section title with its small label above."""
    over = label(over, ico)
    return block(f"{over}<h2>{escape(title)}</h2>", "heading")


def lead(title, over=None, text=None, ico=None):
    """A smaller title inside a panel: label, title, one line."""
    over = label(over, ico)
    body = f"<p>{escape(text)}</p>" if text else ""
    return block(f"{over}<h3>{escape(title)}</h3>{body}", "lead")


def figures(items, over=None, flash=None, ico=None):
    """A row of figures. Each item: (label, value as text, optional kind such as "amber", optional hint).
    `flash`: what the figures belong to; with it, a figure that changes on refresh is washed amber (see `watch`)."""
    def one(label, value, kind="", hint=None):
        title = f' title="{escape(hint)}"' if hint else ""
        mark = watch(f"{flash}/{label}" if flash else None)
        return f'<div{title}><span>{escape(label)}</span><b class="num {kind}"{mark}>{escape(str(value))}</b></div>'

    over = label(over, ico)
    return block(f'{over}<div class="figures">' + "".join(one(*i) for i in items) + "</div>")


def chart_theme(chart, height):
    """An Altair chart for a dark panel: no background, quiet axes. Draw it with `theme=None`."""
    return (chart.properties(height=height, background="transparent").configure_view(stroke=None)
            .configure_axis(labelColor=CHART["muted"], titleColor=CHART["muted"], gridColor=CHART["edge"],
                            domainColor=CHART["edge"], tickColor=CHART["edge"], labelFont=CHART["font"],
                            titleFont=CHART["font"], labelFontSize=10,
                            titleFontWeight="normal"))
