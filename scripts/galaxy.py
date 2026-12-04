#!/usr/bin/env python3
"""
Galaxy profile generator.

Reads galaxy.yml, pulls your contribution calendar (and each project's commit
count) from the GitHub GraphQL API, then writes:

  assets/*-dark.svg, assets/*-light.svg   one pair per section
  README.md                               wires the SVGs together

Usage
  python scripts/galaxy.py            # real data (needs GITHUB_TOKEN)
  python scripts/galaxy.py --demo     # fake data, no token, for previewing
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import random
import sys
import urllib.request
from pathlib import Path
from xml.sax.saxutils import escape

import yaml

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
W = 830  # GitHub's README column width

FONT = ("ui-monospace, SFMono-Regular, 'SF Mono', Menlo, Consolas, "
        "'Liberation Mono', monospace")

THEMES = {
    "dark": dict(fg="#e6edf3", mid="#8b949e", dim="#545d68",
                 line="#21262d", star="#ffffff"),
    "light": dict(fg="#1f2328", mid="#59636e", dim="#8c959f",
                  line="#d8dee4", star="#1f2328"),
}


# ── helpers ──────────────────────────────────────────────────────────────
def spaced(text: str, gap: str = " ") -> str:
    """D E B - letter-spacing that renders the same in every browser."""
    return gap.join(text)


def svg(width: int, height: int, body: str, style: str = "") -> str:
    css = f"<style>{style}</style>" if style else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
            f'height="{height}" viewBox="0 0 {width} {height}" '
            f'font-family="{FONT}">{css}{body}</svg>')


def text(x, y, s, size, fill, anchor="start", extra=""):
    return (f'<text x="{x}" y="{y}" font-size="{size}" fill="{fill}" '
            f'text-anchor="{anchor}" style="white-space:pre" {extra}>'
            f'{escape(str(s))}</text>')


def seeded(key: str) -> random.Random:
    return random.Random(int(hashlib.md5(key.encode()).hexdigest()[:8], 16))


# ── data ─────────────────────────────────────────────────────────────────
def gql(query: str, variables: dict, token: str) -> dict:
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"bearer {token}",
                 "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        out = json.load(r)
    if out.get("errors"):
        raise RuntimeError(out["errors"])
    return out["data"]


def fetch_calendar(user: str, token: str):
    q = """query($u:String!){user(login:$u){contributionsCollection{
      contributionCalendar{totalContributions weeks{contributionDays{
      date contributionCount}}}}}}"""
    cal = gql(q, {"u": user}, token)["user"]["contributionsCollection"][
        "contributionCalendar"]
    days = [(d["date"], d["contributionCount"])
            for w in cal["weeks"] for d in w["contributionDays"]]
    return days, cal["totalContributions"]


def fetch_commits(repo: str, token: str) -> int | None:
    owner, name = repo.split("/", 1)
    q = """query($o:String!,$n:String!){repository(owner:$o,name:$n){
      defaultBranchRef{target{... on Commit{history{totalCount}}}}}}"""
    try:
        ref = gql(q, {"o": owner, "n": name}, token)["repository"][
            "defaultBranchRef"]
        return ref["target"]["history"]["totalCount"]
    except Exception as e:  # private, renamed, empty: just skip sizing
        print(f"  ! commit count for {repo}: {e}", file=sys.stderr)
        return None


def demo_calendar():
    rnd = random.Random(7)
    today = dt.date.today()
    days = []
    for i in range(365):
        d = today - dt.timedelta(days=364 - i)
        k = max(0, (i - 250) / 115)
        if i < 250:
            c = rnd.randint(1, 3) if rnd.random() < .04 else 0
        else:
            c = rnd.randint(1, int(3 + 11 * k)) if rnd.random() < .35 + .55 * k else 0
        days.append((d.isoformat(), c))
    return days, sum(c for _, c in days)


# ── sections ─────────────────────────────────────────────────────────────
def header(cfg, t):
    h = 120
    body = text(W / 2, 62, spaced(cfg["name"].upper(), "  "), 30, t["fg"],
                "middle", 'font-weight="500"')
    body += text(W / 2, 100, cfg["tagline"], 14, t["mid"], "middle")
    return svg(W, h, body)


def link_chip(label, first, t):
    s = ("" if first else "·  ") + label
    w = len(s) * 8 + 16
    return svg(w, 26, text(w / 2, 17, s, 13, t["mid"], "middle"))


def spiral(days, total, t):
    h, cx, cy = 440, W / 2, 200
    n = len(days)
    ranked = sorted(range(n), key=lambda i: -days[i][1])
    bright = {i for i in ranked[:14] if days[i][1] > 0}
    dots = []
    for i, (date, c) in enumerate(days):
        rnd = seeded(date)
        th = i / n * 7 + (i % 2) * math.pi
        rad = 10 + i / n * 330
        x = math.cos(th) * rad + (rnd.random() - .5) * 7
        y = math.sin(th) * rad + (rnd.random() - .5) * 7
        if c:
            r = 1.0 + min(c, 20) / 5.5
            op = .38 + min(c, 20) / 32
        else:
            r, op = .8, .22
        cls = ""
        if i in bright:
            cls = f' class="tw" style="animation-delay:{rnd.random() * 4:.2f}s"'
        dots.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.2f}" '
                    f'fill="{t["star"]}" opacity="{op:.2f}"{cls}/>')
    style = (".spin{animation:spin 300s linear infinite;transform-box:fill-box;"
             "transform-origin:center}"
             "@keyframes spin{to{transform:rotate(360deg)}}"
             ".tw{animation:tw 4s ease-in-out infinite}"
             "@keyframes tw{50%{opacity:.2}}"
             "@media (prefers-reduced-motion:reduce){.spin,.tw{animation:none}}")
    body = (f'<g transform="translate({cx} {cy}) scale(1 .6)">'
            f'<g class="spin"><circle r="352" fill="none"/>{"".join(dots)}'
            f'<circle r="4.5" fill="{t["star"]}"/></g></g>')
    caption = f"{total:,} · CONTRIBUTIONS · LAST 365 DAYS"
    body += text(cx, h - 18, spaced(caption), 12, t["mid"], "middle")
    return svg(W, h, body, style)


def label(s, t):
    return svg(W, 52, text(0, 34, "—  " + spaced(s.upper()).replace("   ", "     "), 12, t["dim"]))


def kv(rows: dict, t, key_w=150):
    h = len(rows) * 30 + 6
    body = ""
    for i, (k, v) in enumerate(rows.items()):
        y = 20 + i * 30
        body += text(0, y, k, 13, t["dim"]) + text(key_w, y, v, 14, t["fg"])
    return svg(W, h, body)


def project_row(i, p, commits, max_commits, last, t):
    linked = bool(p.get("repo"))
    h = 54
    if commits:
        r = 2 + 4 * math.sqrt(commits / max_commits)
        op = 1
    else:
        r, op = 2.5, .5
    body = text(0, 32, f"{i:02d}", 12, t["dim"])
    body += (f'<circle cx="52" cy="27.5" r="{r:.1f}" fill="{t["star"]}" '
             f'opacity="{op}"/>')
    body += (f'<text x="70" y="32" font-size="15" fill="{t["fg"]}">'
             f'{escape(p["name"])}<tspan dx="16" font-size="13" '
             f'fill="{t["dim"]}">{escape(p["desc"])}</tspan></text>')
    if commits:
        body += text(W - 30, 32, f"{commits} commits", 11, t["dim"], "end")
    if linked:
        body += text(W - 2, 32, "→", 15, t["mid"], "end")
    if not last:
        body += f'<line x1="0" x2="{W}" y1="{h - .5}" y2="{h - .5}" stroke="{t["line"]}"/>'
    return svg(W, h, body)


def lines(items, t, prefix="", color="fg", size=14):
    h = len(items) * 30 + 6
    body = "".join(text(0, 20 + i * 30, prefix + s, size, t[color])
                   for i, s in enumerate(items))
    return svg(W, h, body)


def mission(m, first, last, t, w):
    h, cy = 84, 28
    x0 = w / 2 if first else 0
    x1 = w / 2 if last else w
    body = f'<line x1="{x0}" x2="{x1}" y1="{cy}" y2="{cy}" stroke="{t["line"]}" stroke-width="1.5"/>'
    r = float(m.get("size", 3)) * 1.4
    if not m.get("pending"):
        body += f'<circle cx="{w / 2}" cy="{cy}" r="{r}" fill="{t["star"]}"/>'
        color = t["mid"]
    else:
        body += (f'<circle cx="{w / 2}" cy="{cy}" r="{r + 2}" fill="none" '
                 f'stroke="{t["dim"]}" stroke-dasharray="2 2"/>')
        color = t["dim"]
    body += text(w / 2, 66, m["label"], 12, color, "middle")
    return svg(int(w), h, body)


def footer(cfg, t):
    body = text(W / 2, 40, "✦   " + spaced(cfg["footer"]), 12, t["dim"], "middle")
    if cfg.get("coordinates"):
        body += text(W / 2, 66, cfg["coordinates"], 11, t["dim"], "middle")
    return svg(W, 84, body)


# ── assembly ─────────────────────────────────────────────────────────────
def picture(name, alt, width="100%"):
    return (f'<picture><source media="(prefers-color-scheme: dark)" '
            f'srcset="assets/{name}-dark.svg"><img src="assets/{name}-light.svg" '
            f'{f"width={chr(34)}{width}{chr(34)} " if width else ""}'
            f'alt="{escape(alt)}"></picture>')


def main():
    demo = "--demo" in sys.argv
    cfg = yaml.safe_load((ROOT / "galaxy.yml").read_text(encoding="utf-8"))
    token = os.environ.get("GITHUB_TOKEN", "")

    if demo or not token:
        if not demo:
            print("No GITHUB_TOKEN set, using demo data.", file=sys.stderr)
        days, total = demo_calendar()
        commits = [None] * len(cfg["projects"])
        if demo:
            commits = [c if p.get("repo") else None for p, c in
                       zip(cfg["projects"], [212, 140, 96, 74, 38])]
    else:
        days, total = fetch_calendar(cfg["username"], token)
        commits = [fetch_commits(p["repo"], token) if p.get("repo") else None
                   for p in cfg["projects"]]
    max_c = max([c for c in commits if c] or [1])

    ASSETS.mkdir(exist_ok=True)
    for old in ASSETS.glob("*.svg"):
        old.unlink()

    def write(name, fn):
        for theme, t in THEMES.items():
            (ASSETS / f"{name}-{theme}.svg").write_text(fn(t), encoding="utf-8")

    md = ["<!-- Generated by scripts/galaxy.py from galaxy.yml. "
          "Edit galaxy.yml, not this file. -->", "",
          '<div align="center">', "",
          picture("header", f'{cfg["name"]} - {cfg["tagline"]}'), ""]
    write("header", lambda t: header(cfg, t))

    chips = []
    for i, l in enumerate(cfg.get("links", [])):
        name = f"link-{i}"
        write(name, lambda t, l=l, i=i: link_chip(l["label"], i == 0, t))
        chips.append(f'<a href="{escape(l["url"])}">'
                     f'{picture(name, l["label"], None)}</a>')
    md += ["".join(chips), "", "<br>", ""]

    write("spiral", lambda t: spiral(days, total, t))
    md += [picture("spiral", f"{total} contributions in the last year, "
                   "drawn as a spiral galaxy"), "", "</div>", ""]

    def section(key, title, fn):
        write(f"label-{key}", lambda t: label(title, t))
        write(key, fn)
        md.extend([picture(f"label-{key}", title),
                   picture(key, title), ""])

    section("about", "about", lambda t: kv(cfg["about"], t))

    write("label-work", lambda t: label("selected work", t))
    md.append(picture("label-work", "Selected work"))
    projects = cfg["projects"]
    for i, p in enumerate(projects, 1):
        name = f"project-{i:02d}"
        c = commits[i - 1]
        write(name, lambda t, i=i, p=p, c=c: project_row(
            i, p, c, max_c, i == len(projects), t))
        pic = picture(name, p["name"] + " - " + p["desc"])
        md.append(f'<a href="https://github.com/{p["repo"]}">{pic}</a>'
                  if p.get("repo") else pic)
    md.append("")

    section("stack", "stack", lambda t: lines(cfg["stack"], t, color="mid"))

    ms = cfg.get("missions", [])
    if ms:
        write("label-missions", lambda t: label("missions", t))
        md.append(picture("label-missions", "Missions"))
        w = W / len(ms)
        pct = f"{math.floor(10000 / len(ms)) / 100}%"
        cells = []
        for i, m in enumerate(ms):
            name = f"mission-{i}"
            write(name, lambda t, m=m, i=i: mission(
                m, i == 0, i == len(ms) - 1, t, w))
            pic = picture(name, m["label"], pct)
            cells.append(f'<a href="{escape(m["url"])}">{pic}</a>'
                         if m.get("url") else pic)
        md += ["<p>" + "".join(cells) + "</p>", ""]

    section("now", "now", lambda t: kv(cfg["now"], t, key_w=120))

    if cfg.get("field_notes"):
        section("notes", "field notes",
                lambda t: lines(cfg["field_notes"], t, prefix="›  ", size=13))

    write("footer", lambda t: footer(cfg, t))
    md += ["<br>", "", picture("footer", cfg["footer"]), ""]

    (ROOT / "README.md").write_text("\n".join(md), encoding="utf-8")
    print(f"Wrote README.md and {len(list(ASSETS.glob('*.svg')))} SVGs "
          f"({total} contributions).")


if __name__ == "__main__":
    main()
