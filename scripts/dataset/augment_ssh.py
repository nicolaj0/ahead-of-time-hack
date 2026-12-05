"""Synthesise a second SSH server (LabSZ2) from the real Loghub LabSZ log.

Each real attacking /24 is remapped to a new /24 and its whole campaign is shifted
forward in time (0 to 72 h, kept inside the real date range): LabSZ2 only replays
campaigns LabSZ already saw, so no synthetic line reveals the real future.
"""
import csv
import random
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta

SEED = 42
MAX_SHIFT_H = 72
IP_RE = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\b")
PID_RE = re.compile(r"sshd\[(\d+)\]")


def parse_ts(line):
    # Syslog has no year: the log runs from Dec 2016 to Jan 2017.
    year = 2016 if line.startswith("Dec") else 2017
    return datetime.strptime(f"{year} {line[:15]}", "%Y %b %d %H:%M:%S")


def fmt_ts(dt):
    return f"{dt:%b} {dt.day:>2} {dt:%H:%M:%S}"


def net24(m):
    return ".".join(m.groups()[:3])


def main(src, dst, mapping):
    rng = random.Random(SEED)
    lines = [l.rstrip("\n") for l in open(src, errors="ignore") if l.strip()]
    stamps = [parse_ts(l) for l in lines]
    start, end = min(stamps), max(stamps)

    # PIDs are reused over 28 days, so a session's network is the last IP seen on that PID.
    current, line_net, all_nets = {}, [], set()
    for line in lines:
        m, p = IP_RE.search(line), PID_RE.search(line)
        all_nets.update(net24(x) for x in IP_RE.finditer(line))
        if m and p:
            current[p.group(1)] = net24(m)
        line_net.append(current.get(p.group(1)) if p else (net24(m) if m else None))

    span = defaultdict(lambda: [end, start])
    for net, ts in zip(line_net, stamps):
        if net:
            s = span[net]
            s[0], s[1] = min(s[0], ts), max(s[1], ts)

    used = set(all_nets)
    new_net, shift = {}, {}
    for net in sorted(all_nets):
        first, last = span.get(net, (start, end))
        while True:
            cand = f"{rng.randint(11, 223)}.{rng.randint(0, 255)}.{rng.randint(0, 255)}"
            if cand not in used:
                used.add(cand)
                new_net[net] = cand
                break
        hi = min(MAX_SHIFT_H * 3600, (end - last).total_seconds())
        shift[net] = timedelta(seconds=rng.uniform(0, hi) if hi > 0 else 0)

    out = []
    for line, ts, net in zip(lines, stamps, line_net):
        delta = shift[net] if net else timedelta(0)
        body = line[15:].replace(" LabSZ ", " LabSZ2 ", 1)
        body = IP_RE.sub(lambda x: f"{new_net[net24(x)]}.{x.group(4)}", body)
        body = PID_RE.sub(lambda x: f"sshd[{int(x.group(1)) + 100000}]", body)
        out.append((ts + delta, fmt_ts(ts + delta) + body))

    out.sort(key=lambda t: t[0])
    with open(dst, "w") as f:
        f.writelines(l + "\n" for _, l in out)
    print(f"{len(out)} synthetic lines -> {dst} ({len(new_net)} networks remapped)")

    with open(mapping, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["network", "source", "real_network", "shift_hours"])
        for net in sorted(new_net):
            w.writerow([f"{net}.0/24", "real", f"{net}.0/24", 0])
            w.writerow([f"{new_net[net]}.0/24", "synthetic", f"{net}.0/24", round(shift[net].total_seconds() / 3600, 2)])


if __name__ == "__main__":
    main(*sys.argv[1:4])
