"""Demo video v4 for the pitch: "the skeptical analyst". Same pipeline as demo_video_v3.py (offline Windows TTS,
burned-in subtitles, ClickHouse-driven scenes, real screen captures with a slow pan/zoom), new narration and scenes.

Usage (repo root, CLICKHOUSE_* env vars set, read-only):
    python scripts/demo_video_v4.py --out video/soc_demo_v4.mp4 --screens <dir> [--fps 30] [--preview 5,30,60]

<dir> holds the captures named in demo_video_v4_screens.json. The terminal still of the honeypot is drawn by this
script (a reconstruction, labelled as such), not captured.
"""
import argparse
import json
import pathlib
import subprocess
import sys
import tempfile
import wave

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import demo_video_v3 as v3  # noqa: E402
from demo_video import BG, FG, GREEN, MUTED, ORANGE, RED, box, fade, text  # noqa: E402

import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import Rectangle  # noqa: E402

from hack import data  # noqa: E402

# ---------------------------------------------------------------- narration (verbatim from the pitch script)

NARRATION = [
    ("skeptic", "Julien runs the night shift of a SOC. He has seen a lot of \"AI for security\". Most of it pages him "
                "more, not less. So tonight he installs ours, and he tests it like an attacker would. Three questions: "
                "does it catch a real attack? Can it see trouble coming? And will it ever act behind his back?"),
    ("q1", "He starts a real SSH honeypot on his laptop, closed to the network, and breaks into it himself. Six wrong "
           "passwords, then one that works. Each event lands in ClickHouse Cloud, without the password, parsed by the "
           "same SQL as six hundred fifty five thousand real log lines. About twenty seconds later, his console raises "
           "a P1: a login got through after failures. Block is greyed out: someone really logged in, a block could "
           "lock out a real user. First point to us. But detection is easy. He wants more."),
    ("forecast", "For a hundred forty seven attacking networks, Timestral forecasts the next six hours, every hour: an "
                 "expected case and a worst case. Julien does not trust a demo, so we show him a week the model never "
                 "saw."),
    ("backtest", "Two hundred and seven at-risk windows. The simple rule raised one hundred and seven false alarms. Ours "
                 "raised sixteen. The simple rule catches a few more windows. We say it. Fewer pages is the point."),
    ("q3", "A team of Mistral Large 4 agents prepares the case: one reads the activity, one the forecast, one proposes, "
           "a critic challenges, a drafter writes the ticket. They never read a raw log line, only counts: these logs "
           "are written by attackers. They choose from three actions only, and a guardrail in code refuses a block "
           "when real users log in. Then they stop. Julien decides. Approve, another response, or escalate to his "
           "lead. Nothing is executed. His click records the decision."),
    ("langfuse", "Every run is a Langfuse trace: each agent, each Mistral call, tokens, latency, about a cent per "
                 "incident. And three evals on the same trace: did the critic lower the action, did the analyst "
                 "approve, and, once we know what followed, was the action right. On replayed incidents: right twenty "
                 "six times out of twenty nine."),
    ("verdict", "Julien is still a skeptic. But tonight his phone rang once, for a real break-in, with the evidence "
                "ready, and nothing happened without him. Forecast with Timestral. Data in ClickHouse. Agents on "
                "Mistral. Every step in Langfuse. A human decides."),
]


# ---------------------------------------------------------------- drawn scenes

def s_skeptic(fig, t, dur, d):
    text(fig, 0.5, 0.80, "The skeptical analyst", size=30, color=MUTED, ha="center", alpha=fade(t, 0.2))
    text(fig, 0.5, 0.66, "“Most ‘AI for security’ pages me more, not less.”", size=50,
         weight="bold", ha="center", alpha=fade(t, 0.8))
    text(fig, 0.5, 0.575, "Julien, SOC night shift", size=26, color=MUTED, ha="center", alpha=fade(t, 1.6))
    qs = [("1", "Does it catch a real attack?", 0.62), ("2", "Can it see trouble coming?", 0.75),
          ("3", "Will it ever act behind his back?", 0.86)]
    for i, (n, q, at) in enumerate(qs):
        a = fade(t, dur * at - 1.2)
        y = 0.43 - i * 0.085
        box(fig, 0.27, y - 0.032, 0.46, 0.064, edge=ORANGE, alpha=a, r=0.01)
        text(fig, 0.295, y, n, size=26, weight="bold", color=ORANGE, va="center", alpha=a)
        text(fig, 0.33, y, q, size=26, color=FG, va="center", alpha=a)


def s_verdict(fig, t, dur, d):
    b = d["bt"]
    text(fig, 0.5, 0.78, "The verdict", size=30, color=MUTED, ha="center", alpha=fade(t, 0.2))
    text(fig, 0.5, 0.66, "One page tonight: a real break-in, evidence ready.", size=38, weight="bold", ha="center",
         alpha=fade(t, 0.8))
    text(fig, 0.5, 0.58, f"{b['false_alarms_median']} false alarms instead of {b['false_alarms_persistence']} "
         "on a week the model never saw", size=26, color=ORANGE, ha="center", alpha=fade(t, 2.0))
    techs = [("Timestral", "forecast"), ("ClickHouse", "data"), ("Mistral Large 4", "agents"), ("Langfuse", "every step")]
    for i, (name, role) in enumerate(techs):
        a = fade(t, dur * 0.45 + i * 1.3)
        x = 0.06 + i * 0.225
        box(fig, x, 0.33, 0.205, 0.15, edge=MUTED, alpha=a, r=0.012)
        text(fig, x + 0.1025, 0.425, name, size=27, weight="bold", ha="center", va="center", alpha=a)
        text(fig, x + 0.1025, 0.37, role, size=20, color=MUTED, ha="center", va="center", alpha=a)
    text(fig, 0.5, 0.21, "A human decides.", size=46, weight="bold", color=GREEN, ha="center",
         alpha=fade(t, dur - 3.2))


SCENE_FN = {"skeptic": s_skeptic, "forecast": v3.s_forecast, "backtest": v3.s_backtest, "verdict": s_verdict}


# ---------------------------------------------------------------- terminal still (reconstruction)

def terminal_card(path):
    """Dark terminal with the ssh session into the honeypot, and the collector's output. Not a capture."""
    fig = plt.figure(figsize=(16, 9), dpi=100)
    fig.patch.set_facecolor(BG)
    mono = dict(family="monospace", fontsize=22)

    def panel(x, y, w, h, title, lines):
        fig.add_artist(Rectangle((x, y), w, h, transform=fig.transFigure, facecolor="#0b0d10",
                                 edgecolor="#3a3f47", linewidth=2))
        fig.add_artist(Rectangle((x, y + h - 0.06), w, 0.06, transform=fig.transFigure, facecolor="#1d2127",
                                 edgecolor="#3a3f47", linewidth=2))
        for j, c in enumerate(("#ff5f56", "#ffbd2e", "#27c93f")):
            fig.text(x + 0.02 + j * 0.022, y + h - 0.03, "●", color=c, fontsize=18, va="center")
        fig.text(x + w / 2, y + h - 0.03, title, color="#9aa3ad", fontsize=17, ha="center", va="center")
        for j, (s, col) in enumerate(lines):
            fig.text(x + 0.02, y + h - 0.11 - j * 0.058, s, color=col, va="center", **mono)

    g, w_, m = "#7ee787", "#e6edf3", "#9aa3ad"
    panel(0.04, 0.33, 0.92, 0.62, "attacker  —  ssh into the honeypot", [
        ("$ ssh -p 2222 root@127.0.0.1", g),
        ("root@127.0.0.1's password:", w_),
        ("Permission denied, please try again.", w_),
        ("root@127.0.0.1's password:", w_),
        ("Permission denied, please try again.", w_),
        ("root@127.0.0.1's password:", w_),
        ("Permission denied, please try again.", w_),
        ("root@127.0.0.1's password:", w_),
        ("root@svr04:~# ", g),
    ])
    panel(0.04, 0.05, 0.92, 0.24, "collector  —  honeypot log to ClickHouse", [
        ("cowrie.json -> ssh_raw   (passwords dropped)", m),
        ("writing to <service>.clickhouse.cloud (cloud)", g),
    ])
    fig.savefig(path, dpi=100, facecolor=BG)
    plt.close(fig)


# ---------------------------------------------------------------- main (as v3, with the v4 scenes)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="soc_demo_v4.mp4")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--voice", default="Microsoft Zira Desktop")
    ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--preview", default=None, help="comma-separated times in seconds: write PNG stills instead")
    ap.add_argument("--screens", required=True, help="folder of real screen captures")
    ap.add_argument("--screens-map", default=str(pathlib.Path(__file__).with_name("demo_video_v4_screens.json")))
    a = ap.parse_args()
    out = pathlib.Path(a.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    d = v3.load(data.client())
    work = pathlib.Path(tempfile.mkdtemp(prefix="v4_", dir=out.parent))
    terminal_card(work / "terminal.png")
    m = json.loads(pathlib.Path(a.screens_map).read_text(encoding="utf-8"))
    for key, stills in m["scenes"].items():
        for st in stills:
            st["path"] = str(work / "terminal.png") if st["image"] == "@terminal" else \
                str(pathlib.Path(a.screens) / st["image"])
            if not pathlib.Path(st["path"]).exists():
                raise SystemExit(f"missing screen {st['path']}")
        v3.SCREENS[key] = stills
    v3.SCENE_FN.update(SCENE_FN)

    audio = None if a.no_audio else v3.tts([n for _, n in NARRATION], work, a.voice)
    scenes = v3.plan(audio, NARRATION)
    spans = v3.timeline([s[2] for s in scenes])
    cues_by = [v3.subtitle_cues(n, v3.PAD, sp) for (_, n, _, sp) in scenes]
    total = spans[-1][1]

    lines, srt, k = [], [], 1
    for (key, narr, dur, _), (t0, t1), cues in zip(scenes, spans, cues_by):
        tag = f"  [real screens: {len(v3.SCREENS[key])} stills]" if key in v3.SCREENS else ""
        lines.append(f"{v3.srt_time(t0)[:-4]} - {v3.srt_time(t1)[:-4]}  ({dur:.1f} s)  {key}{tag}\n{narr}\n")
        for c0, c1, s in cues:
            srt.append(f"{k}\n{v3.srt_time(t0 + c0)} --> {v3.srt_time(t0 + c1)}\n{s}\n")
            k += 1
    out.with_name(out.stem + "_narration.txt").write_text("\n".join(lines) + f"\nTotal {total:.1f} s\n",
                                                          encoding="utf-8")
    out.with_suffix(".srt").write_text("\n".join(srt), encoding="utf-8")
    print("\n".join(lines))
    print(f"total {total:.1f} s, audio: {'yes (' + a.voice + ')' if audio else 'no'}", flush=True)

    W, H, DPI = v3.W, v3.H, v3.DPI
    fig = plt.figure(figsize=(W / DPI, H / DPI), dpi=DPI)
    if a.preview:
        for g in [float(x) for x in a.preview.split(",")]:
            for (key, _, dur, _), (t0, t1), cues in zip(scenes, spans, cues_by):
                if g < t1:
                    v3.draw(fig, key, g - t0, dur, d, cues)
                    fig.savefig(out.parent / f"v4_preview_{g:05.1f}s_{key}.png", dpi=DPI)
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
        while frame_total / a.fps < t1:
            v3.draw(fig, key, frame_total / a.fps - t0, dur, d, cues)
            fig.canvas.draw()
            writer.send(np.ascontiguousarray(np.asarray(fig.canvas.buffer_rgba())[:, :, :3]))
            frame_total += 1
        print(f"  {key:9} done ({frame_total / a.fps:.0f} / {total:.0f} s)", flush=True)
    writer.close()
    plt.close(fig)

    if audio:
        prm = v3.wav_info(audio[0])[0]
        rate, width, ch = prm.framerate, prm.sampwidth, prm.nchannels
        buf = bytearray()
        for (key, _, dur, sp), (t0, t1), p in zip(scenes, spans, audio):
            buf += b"\0" * max(0, int(round(t0 * rate)) * width * ch - len(buf))
            buf += b"\0" * (int(v3.PAD * rate) * width * ch)
            buf += v3.wav_info(p)[1]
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
