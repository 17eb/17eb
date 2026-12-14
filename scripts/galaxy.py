#!/usr/bin/env python3
"""
Galaxy profile generator.

Reads galaxy.yml, pulls your contribution calendar, per-repo commit days and
past years from the GitHub GraphQL API, then writes:

  assets/*-dark.svg, assets/*-light.svg   one pair per section
  README.md                               wires the SVGs together

Usage
  python scripts/galaxy.py                  # real data (needs GITHUB_TOKEN)
  python scripts/galaxy.py --demo           # fake data, no token, for previewing
  python scripts/galaxy.py --demo sparse    # a quiet year (~300 contributions)
  python scripts/galaxy.py --demo heavy     # a busy year (~6,000 contributions)
"""
from __future__ import annotations

import bisect
import datetime as dt
import hashlib
import json
import math
import os
import random
import statistics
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
                 line="#21262d", star="#ffffff", bg="#0d1117",
                 tints=["#AFA9EC", "#85B7EB", "#5DCAA5",
                        "#F0997B", "#FAC775", "#ED93B1"]),
    "light": dict(fg="#1f2328", mid="#59636e", dim="#8c959f",
                  line="#d8dee4", star="#1f2328", bg="#ffffff",
                  tints=["#534AB7", "#185FA5", "#0F6E56",
                         "#993C1D", "#854F0B", "#993556"]),
}

# The galaxy sits in a dark "space" panel in both themes, so its inks are
# always the dark palette; only the panel border follows the page theme.
SPACE = "#0b0e14"
INK = THEMES["dark"]

# Galaxy geometry. Everything that turns is drawn in flat "disc space"
# (centred on 0,0) inside translate(GCX GCY) scale(1 TILT); see galaxy().
GH, GCX, GCY = 540, W / 2, 252
R_MAX = 228
TILT = 0.58
DRAW_IN = 4.2          # seconds for the draw-in to reach today
DRAW_STEPS = 40        # draw-in delays are quantised into this many classes
MARGIN = 12            # labels keep this far from the panel edge
CAPTION_TOP = GH - 58  # labels stay above the caption

GALAXY_DEFAULTS = {
    "intro": True,
    "spin_seconds": 360,
    "regions": {"enabled": True, "tint": False,
                "min_commits": 10, "window_days": 21},
    "supernova": True,
    "today_marker": True,
    "past_years": 0,
    "milestones": [],
}


# ── helpers ──────────────────────────────────────────────────────────────
def spaced(text: str, gap: str = " ") -> str:
    """D E B - letter-spacing that renders the same in every browser."""
    return gap.join(text)


def svg(width, height, body: str, style: str = "") -> str:
    css = f"<style>{style}</style>" if style else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:g}" '
            f'height="{height:g}" viewBox="0 0 {width:g} {height:g}" '
            f'font-family="{FONT}">{css}{body}</svg>')


def text(x, y, s, size, fill, anchor="start", extra=""):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" '
            f'text-anchor="{anchor}" style="white-space:pre" {extra}>'
            f'{escape(str(s))}</text>')


def seeded(key: str) -> random.Random:
    return random.Random(int(hashlib.md5(key.encode()).hexdigest()[:8], 16))


def galaxy_cfg(cfg: dict) -> dict:
    g = {**GALAXY_DEFAULTS, **(cfg.get("galaxy") or {})}
    g["regions"] = {**GALAXY_DEFAULTS["regions"], **(g.get("regions") or {})}
    g["milestones"] = g.get("milestones") or []
    return g


def project_key(p: dict) -> str:
    """Repo name used to match per-repo data. Repo-less projects get a key
    the API can never return, so only demo data can give them a region."""
    return (p.get("repo") or f"~{p['name']}").lower()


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


CAL_FIELDS = """contributionCalendar{totalContributions weeks{
  contributionDays{date contributionCount}}}"""


def _calendar(cal):
    days = [(d["date"], d["contributionCount"])
            for w in cal["weeks"] for d in w["contributionDays"]]
    return days, cal["totalContributions"]


def fetch_calendar(user: str, token: str):
    q = f"""query($u:String!){{user(login:$u){{contributionsCollection{{
      {CAL_FIELDS}}}}}}}"""
    return _calendar(gql(q, {"u": user}, token)["user"][
        "contributionsCollection"]["contributionCalendar"])


def fetch_year(user: str, year: int, token: str):
    q = f"""query($u:String!,$f:DateTime!,$t:DateTime!){{user(login:$u){{
      contributionsCollection(from:$f,to:$t){{{CAL_FIELDS}}}}}}}"""
    v = {"u": user, "f": f"{year}-01-01T00:00:00Z",
         "t": f"{year}-12-31T23:59:59Z"}
    return _calendar(gql(q, v, token)["user"]["contributionsCollection"][
        "contributionCalendar"])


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


def fetch_repo_days(user: str, token: str, wanted: set[str]):
    """{repo (lower case): {date: commits}} for the repos in `wanted`."""
    q = """query($u:String!,$c:String){user(login:$u){contributionsCollection{
      commitContributionsByRepository(maxRepositories:100){
        repository{nameWithOwner}
        contributions(first:100,after:$c){pageInfo{hasNextPage endCursor}
          nodes{occurredAt commitCount}}}}}}"""

    def page(cursor):
        return gql(q, {"u": user, "c": cursor}, token)["user"][
            "contributionsCollection"]["commitContributionsByRepository"]

    out: dict[str, dict[str, int]] = {}
    for entry in page(None):
        repo = entry["repository"]["nameWithOwner"].lower()
        if repo not in wanted:
            continue
        days = out.setdefault(repo, {})
        conn = entry["contributions"]
        while True:
            for node in conn["nodes"]:
                d = node["occurredAt"][:10]
                days[d] = days.get(d, 0) + node["commitCount"]
            if not conn["pageInfo"]["hasNextPage"]:
                break
            # The cursor belongs to this repo's list; pick this repo out of
            # the re-fetched page and ignore the rest.
            nxt = [e for e in page(conn["pageInfo"]["endCursor"])
                   if e["repository"]["nameWithOwner"].lower() == repo]
            if not nxt:
                break
            conn = nxt[0]["contributions"]
    return out


# ── demo data ────────────────────────────────────────────────────────────
# Spans (fraction of the year) and styles for the synthetic project windows,
# in config order: long and steady early, bursts, mid-year, and the latest.
DEMO_SPANS = [(.08, .45, "steady"), (.66, .70, "burst"), (.75, .80, "burst"),
              (.50, .60, "mid"), (.90, 1.0, "steady")]


def demo_calendar(kind: str = "demo", today: dt.date | None = None):
    rnd = random.Random({"demo": 7, "sparse": 11, "heavy": 13}[kind])
    today = today or dt.date.today()
    days = []
    for i in range(365):
        d = today - dt.timedelta(days=364 - i)
        if kind == "sparse":
            c = rnd.randint(1, 4) if rnd.random() < .14 else 0
        elif kind == "heavy":
            c = rnd.randint(4, 30) if rnd.random() < .93 else 0
        else:
            k = max(0, (i - 250) / 115)
            if i < 250:
                c = rnd.randint(1, 3) if rnd.random() < .06 else 0
            else:
                c = (rnd.randint(1, int(3 + 11 * k))
                     if rnd.random() < .35 + .55 * k else 0)
        days.append((d.isoformat(), c))
    return days


def demo_data(cfg: dict, kind: str = "demo", today: dt.date | None = None):
    days = demo_calendar(kind, today)
    n = len(days)
    counts = [c for _, c in days]
    repo_days: dict[str, dict[str, int]] = {}
    rnd = random.Random(42)
    keep = {"sparse": .25, "demo": 1, "heavy": 1}[kind]
    for p, (a, b, style) in zip(cfg.get("projects", []), DEMO_SPANS):
        per = repo_days.setdefault(project_key(p), {})
        for i in range(int(a * n), min(n, int(b * n))):
            if rnd.random() > keep:
                continue
            if style == "burst":
                c = rnd.randint(4, 12)
            elif rnd.random() < (.7 if style == "steady" else .6):
                c = rnd.randint(1, 4 if style == "steady" else 6)
            else:
                continue
            per[days[i][0]] = c
            counts[i] += c
    days = [(d, c) for (d, _), c in zip(days, counts)]
    year = (today or dt.date.today()).year
    past = []
    for k in range(1, galaxy_cfg(cfg)["past_years"] + 1):
        r = random.Random(year - k)
        pd = [(f"{year - k}-{j:03d}", r.randint(1, 4) if r.random() < .3 else 0)
              for j in range(365)]
        past.append((year - k, pd, sum(c for _, c in pd)))
    commits = [c if p.get("repo") else None for p, c in
               zip(cfg.get("projects", []), [212, 140, 96, 74, 38])]
    return dict(days=days, total=sum(counts), commits=commits,
                repo_days=repo_days, past=past)


def real_data(cfg: dict, token: str):
    user = cfg["username"]
    g = galaxy_cfg(cfg)
    days, total = fetch_calendar(user, token)
    projects = cfg.get("projects", [])
    commits = [fetch_commits(p["repo"], token) if p.get("repo") else None
               for p in projects]
    repo_days = {}
    if g["regions"]["enabled"]:
        try:
            repo_days = fetch_repo_days(
                user, token, {project_key(p) for p in projects if p.get("repo")})
        except Exception as e:
            print(f"  ! per-repo commit days: {e}", file=sys.stderr)
    past = []
    this_year = dt.date.fromisoformat(days[-1][0]).year
    for k in range(1, int(g["past_years"]) + 1):
        try:
            pd, pt = fetch_year(user, this_year - k, token)
            past.append((this_year - k, pd, pt))
        except Exception as e:
            print(f"  ! year {this_year - k}: {e}", file=sys.stderr)
    return dict(days=days, total=total, commits=commits,
                repo_days=repo_days, past=past)


# ── galaxy math ──────────────────────────────────────────────────────────
def rank_q(c: int, active: list[int]) -> float:
    """Midpoint percentile of c within the sorted non-zero day counts."""
    if not c or not active:
        return 0.0
    lo, hi = bisect.bisect_left(active, c), bisect.bisect_right(active, c)
    return (lo + (hi - lo) / 2) / len(active)


def max_stars(active: list[int]) -> int:
    typical = statistics.median(active) if active else 0
    return max(1, min(7, round(math.log2(1 + typical) * 1.6)))


def day_position(i: int, n: int, date: str):
    """Disc-space position (px, py) and arm radius for day i of n."""
    rnd = seeded(date)
    th = i / n * 7 + (i % 2) * math.pi
    rad = 10 + i / n * R_MAX
    px = math.cos(th) * rad + (rnd.random() - .5) * 7
    py = math.sin(th) * rad + (rnd.random() - .5) * 7
    return px, py, rad


def project(px, py, deg=0.0):
    """Screen point of disc point (px, py) once the disc has turned `deg`
    degrees in its spin direction (CSS rotate(-deg), then the tilt)."""
    a = math.radians(deg)
    x = px * math.cos(a) + py * math.sin(a)
    y = -px * math.sin(a) + py * math.cos(a)
    return GCX + x, GCY + y * TILT


def orbit_angles(spin_seconds) -> list[int]:
    """Angles at which label layout is checked: the whole turn if it spins."""
    return list(range(0, 360, 10)) if spin_seconds else [0]


def assign_days(dates: list[str], keys: list[str], repo_days: dict):
    """Day index -> project index with the most commits that day.
    Ties go to the project listed first in galaxy.yml."""
    out = {}
    for i, d in enumerate(dates):
        best, best_c = None, 0
        for j, k in enumerate(keys):
            c = repo_days.get(k, {}).get(d, 0)
            if c > best_c:
                best, best_c = j, c
        if best is not None:
            out[i] = best
    return out


def best_window(counts: list[int], w: int):
    """(start, end) of the earliest max-sum window, or None if all zero."""
    if not counts or not any(counts):
        return None
    w = max(1, min(w, len(counts)))
    s = best = sum(counts[:w])
    start = 0
    for i in range(1, len(counts) - w + 1):
        s += counts[i + w - 1] - counts[i - 1]
        if s > best:
            best, start = s, i
    return start, start + w


def anchor_day(counts: list[int], start: int, end: int) -> int:
    tot = sum(counts[start:end])
    return round(sum(i * counts[i] for i in range(start, end)) / tot)


def find_regions(cfg, data, g):
    """Labelled clusters, biggest first, plus the day -> project assignment."""
    if not g["regions"]["enabled"]:
        return [], {}
    projects = cfg.get("projects", [])
    keys = [project_key(p) for p in projects]
    dates = [d for d, _ in data["days"]]
    assigned = assign_days(dates, keys, data["repo_days"])
    regions = []
    for j, p in enumerate(projects):
        per = data["repo_days"].get(keys[j], {})
        total = sum(per.get(d, 0) for d in dates)
        if total < g["regions"]["min_commits"]:
            continue
        own = [per.get(d, 0) if assigned.get(i) == j else 0
               for i, d in enumerate(dates)]
        win = best_window(own, int(g["regions"]["window_days"]))
        if not win:
            continue
        regions.append(dict(j=j, name=p["name"], total=total, start=win[0],
                            end=win[1], anchor=anchor_day(own, *win)))
    regions.sort(key=lambda r: -r["total"])
    return regions, assigned


def boxes_overlap(a, b, pad=2):
    return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or
                a[3] + pad <= b[1] or b[3] + pad <= a[1])


def label_size(line1: str, line2: str | None):
    return (max(len(line1) * 7, len(line2 or "") * 6) + 6,
            29 if line2 else 16)


def _in_box(pt, box, pad=2):
    return (box[0] - pad <= pt[0] <= box[2] + pad and
            box[1] - pad <= pt[1] <= box[3] + pad)


def _leader_points(sx, sy, ex, ey, deg, steps=8):
    """Screen points along a leader at one angle, for crossing checks."""
    return [project(sx + (ex - sx) * k / steps, sy + (ey - sy) * k / steps,
                    deg) for k in range(steps + 1)]


def place_label(px, py, line1, line2, placed, static=(), angles=(0,)):
    """Find a leader length for a label riding on disc point (px, py).

    The text sits further out along the same radius and stays upright while
    the disc turns, so its screen box is checked at every angle in `angles`:
    inside the panel, clear of the `static` boxes, and clear of each label
    in `placed` at the same angle (all labels turn together), with no
    leader running through another label's text. Tries outward
    first (34 px, then +18 px up to 9 times), then inward. Returns a dict
    with the leader, the text point and the per-angle boxes, or None.
    """
    rad = math.hypot(px, py)
    ux, uy = (px / rad, py / rad) if rad > 1 else (1.0, 0.0)
    bw, bh = label_size(line1, line2)
    # Clear the leader end whichever way the radius points on screen.
    e = max(bw / 2 + 4, (bh / 2 + 4) / TILT)
    for sign in (1, -1):
        for k in range(10):
            length = 34 + 18 * k
            if sign < 0 and rad - length - e < 24:
                break
            tx = px + ux * sign * (length + e)
            ty = py + uy * sign * (length + e)
            sx, sy = px + ux * sign * 4, py + uy * sign * 4
            ex, ey = px + ux * sign * length, py + uy * sign * length
            boxes, leads = [], []
            for a_i, deg in enumerate(angles):
                cx, cy = project(tx, ty, deg)
                box = (cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2)
                if (box[0] < MARGIN or box[1] < MARGIN or
                        box[2] > W - MARGIN or box[3] > CAPTION_TOP or
                        any(boxes_overlap(box, s) for s in static) or
                        any(boxes_overlap(box, o["boxes"][a_i])
                            for o in placed)):
                    break
                lead = _leader_points(sx, sy, ex, ey, deg)
                if any(_in_box(pt, o["boxes"][a_i])
                       for o in placed for pt in lead) or any(
                        _in_box(pt, box)
                        for o in placed for pt in o["leads"][a_i]):
                    break
                boxes.append(box)
                leads.append(lead)
            else:
                return dict(sx=sx, sy=sy, ex=ex, ey=ey, tx=tx, ty=ty,
                            bw=bw, bh=bh, boxes=boxes, leads=leads)
    return None


def merge_milestones(regions, milestones, index, near=3):
    """Milestones that land on a project cluster share its label.

    Returns ({region j: milestone label}, {indexes of merged milestones})
    for each milestone dated inside a region's window within `near` days of
    its anchor, so one event is not labelled twice side by side.
    """
    by_region: dict[int, str] = {}
    used: set[int] = set()
    for k, m in enumerate(milestones):
        i = index.get(str(m.get("date", "")))
        if i is None:
            continue
        for r in regions:
            if (r["j"] not in by_region and r["start"] <= i < r["end"]
                    and abs(i - r["anchor"]) <= near):
                by_region[r["j"]] = str(m["label"])
                used.add(k)
                break
    return by_region, used


def year_stats(days):
    streak = best = 0
    months: dict[str, int] = {}
    for d, c in days:
        streak = streak + 1 if c else 0
        best = max(best, streak)
        months[d[:7]] = months.get(d[:7], 0) + c
    active = sum(1 for _, c in days if c)
    busiest = max(months, key=months.get) if any(months.values()) else None
    return best, busiest, active


# ── galaxy svg ───────────────────────────────────────────────────────────
TURN = "transform-box:fill-box;transform-origin:center"


def galaxy_css(spin: float) -> str:
    css = (
        f".d{{animation:din .6s ease-out both;{TURN}}}"
        "@keyframes din{from{opacity:0;transform:scale(3)}"
        "to{opacity:1;transform:scale(1)}}"
        + "".join(f".a{k}{{animation-delay:{k / DRAW_STEPS * DRAW_IN:.2f}s}}"
                  for k in range(DRAW_STEPS))
        + ".tw{animation:tw 4s ease-in-out infinite}"
        "@keyframes tw{50%{opacity:.2}}"
        ".fi{animation:fi 1.2s ease-out both}"
        "@keyframes fi{from{opacity:0}to{opacity:1}}"
        f".sn,.pu{{opacity:0;{TURN}}}"
        ".sn{animation:sn 2.6s ease-out infinite}"
        "@keyframes sn{from{opacity:.9;transform:scale(1)}"
        "to{opacity:0;transform:scale(12)}}"
        ".pu{animation:pu 2s ease-out infinite}"
        "@keyframes pu{from{opacity:.8;transform:scale(1)}"
        "to{opacity:0;transform:scale(4)}}"
    )
    if spin:
        # The disc turns one way and everything that must stay upright or
        # round turns back the same amount over the same time. These turn
        # about their local 0,0 (the SVG default origin), which the parent's
        # translate puts on the pivot; fill-box centring differs in Firefox.
        css += (f".sp{{animation:sp {spin:g}s linear infinite}}"
                f".cs{{animation:cs {spin:g}s linear infinite}}"
                f".sp2{{animation:sp {spin * .6:g}s linear infinite}}"
                "@keyframes sp{to{transform:rotate(-360deg)}}"
                "@keyframes cs{to{transform:rotate(360deg)}}")
    css += ("@media (prefers-reduced-motion:reduce){"
            ".d,.tw,.fi,.sn,.pu,.sp,.cs,.sp2{animation:none}}")
    return css


def delay(s: float) -> str:
    return f' style="animation-delay:{s:.2f}s"'


def f1(v: float) -> str:
    return f"{v:.1f}"


def counter(x, y, inner: str, spin) -> str:
    """Pin `inner` (drawn around 0,0 in screen units) to disc point (x, y):
    it orbits with the disc but stays upright and unsquashed."""
    cls = ' class="cs"' if spin else ""
    return (f'<g transform="translate({f1(x)} {f1(y)})"><g{cls}>'
            f'<g transform="scale(1 {1 / TILT:.4f})">{inner}</g></g></g>')


def round_star(x, y, r, op, spin, extra="") -> str:
    """A star that stays round while the disc turns."""
    cls = ' class="cs"' if spin else ""
    return (f'<g transform="translate({f1(x)} {f1(y)})"><g{cls}>'
            f'<ellipse rx="{f1(r)}" ry="{f1(r / TILT)}" '
            f'fill-opacity="{op:.2f}"{extra}/></g></g>')


def spiral_path(arm: int, offset: float = 0, steps: int = 140) -> str:
    pts = []
    for k in range(steps + 1):
        u = k / steps
        th = u * 7 + arm * math.pi
        rad = max(0.0, 10 + u * R_MAX + offset)
        pts.append(f"{f1(math.cos(th) * rad)} {f1(math.sin(th) * rad)}")
    return "M" + " L".join(pts)


def bulge_layers(steps: int = 14):
    """Radius and opacity of each stacked glow layer, outer first. Many
    faint layers with a smooth falloff read as one glow, not rings."""
    return [(round(6 + 70 * (1 - k / steps) ** 1.6, 1), .014 + .02 * k / steps)
            for k in range(steps)]


def dots_path(points, radius: float, opacity: float, color: str) -> str:
    """Many small dots as one path of zero-length round-capped segments:
    about 13 bytes a dot instead of about 60 for a <circle>."""
    if not points:
        return ""
    d = "".join(f"M{f1(x)} {f1(y)}h0" for x, y in points)
    return (f'<path d="{d}" stroke="{color}" stroke-width="{radius * 2:g}" '
            f'stroke-opacity="{opacity:g}" stroke-linecap="round"/>')


def bucketed_dots(items, sizes, opacities, color) -> str:
    """Draw (x, y, size_index, opacity_index) dots as one path per bucket."""
    buckets: dict[tuple[int, int], list] = {}
    for x, y, si, oi in items:
        buckets.setdefault((si, oi), []).append((x, y))
    return "".join(dots_path(pts, sizes[si], opacities[oi], color)
                   for (si, oi), pts in sorted(buckets.items()))


def starfield(spin_twinkle: bool) -> str:
    """Distant stars behind the galaxy. They never turn."""
    rnd = random.Random(1987)
    sizes, ops = (.35, .6, .9), (.18, .3, .42, .56)
    items, twinkles = [], []
    k = 0
    while k < 140:
        x, y = rnd.uniform(8, W - 8), rnd.uniform(8, GH - 8)
        si, oi = rnd.randrange(3), rnd.randrange(4)
        # Keep the caption and the past-year corners clear.
        if ((y > GH - 52 and abs(x - GCX) < 280) or
                (y < 92 and (x < 118 or x > W - 118))):
            continue
        k += 1
        if spin_twinkle and k % 14 == 0:
            twinkles.append(f'<circle cx="{f1(x)}" cy="{f1(y)}" r="0.9" '
                            f'fill-opacity="0.6" class="tw"'
                            f'{delay(rnd.uniform(0, 6))}/>')
        else:
            items.append((x, y, si, oi))
    return (f'<g fill="{INK["star"]}">'
            + bucketed_dots(items, sizes, ops, INK["star"])
            + "".join(twinkles) + "</g>")


def arm_dust() -> str:
    """Unresolved stars that give the arms their milky texture."""
    rnd = random.Random(2718)
    items = []
    for _ in range(320):
        u = rnd.random() ** .85
        th = u * 7 + rnd.choice((0, math.pi)) + rnd.gauss(0, .05)
        rad = 10 + u * R_MAX + rnd.gauss(0, 5 + u * 9)
        items.append((math.cos(th) * rad, math.sin(th) * rad,
                      rnd.randrange(3), rnd.randrange(4)))
    return bucketed_dots(items, (.35, .55, .8), (.09, .15, .22, .3),
                         INK["star"])


def mini_galaxy(mx, my, year, days, total, intro, spin):
    """A small faint spiral for a past year, with a `2025 · 212` caption."""
    counts = [c for _, c in days]
    buckets = [sum(counts[k * len(counts) // 120:(k + 1) * len(counts) // 120])
               for k in range(120)]
    active = sorted(b for b in buckets if b)
    dots = []
    for k, b in enumerate(buckets):
        th = k / 120 * 5 + (k % 2) * math.pi
        rad = 3 + k / 120 * 40
        op = .15 + .6 * rank_q(b, active) if b else .12
        dots.append(f'<circle cx="{f1(math.cos(th) * rad)}" '
                    f'cy="{f1(math.sin(th) * rad)}" r="0.7" '
                    f'fill-opacity="{op:.2f}"/>')
    cls = ' class="fi"' + delay(DRAW_IN + .2) if intro else ""
    turn = ' class="sp2"' if spin else ""
    return (f'<g{cls} fill="{INK["star"]}">'
            f'<g transform="translate({f1(mx)} {f1(my)}) scale(1 .5)">'
            f'<g{turn}>{"".join(dots)}</g></g>'
            + text(mx, my + 38, f"{year} · {total:,}", 10, INK["dim"], "middle")
            + "</g>")


def label_svg(spot, line1, line2, color, fade_at, intro, spin):
    cls = ' class="fi"' + delay(fade_at) if intro else ""
    lead = (f'<line x1="{f1(spot["sx"])}" y1="{f1(spot["sy"])}" '
            f'x2="{f1(spot["ex"])}" y2="{f1(spot["ey"])}" '
            f'stroke="{INK["dim"]}" stroke-width="0.7" '
            f'vector-effect="non-scaling-stroke"/>')
    if line2:
        words = (text(0, -2, line1, 11, color, "middle")
                 + text(0, 11, line2, 10, INK["dim"], "middle"))
    else:
        words = text(0, 3.5, line1, 10, color, "middle")
    return (f"<g{cls}>{lead}"
            + counter(spot["tx"], spot["ty"], words, spin) + "</g>")


def galaxy(cfg, data, t):
    """The year as a barred spiral galaxy in a dark panel.

    Layers, back to front: panel, distant starfield, core bulge (screen
    space), then the turning disc (arm haze, dust lanes, bar, arm dust,
    nebulae, contribution stars, rings, labels), then past years and the
    caption. The disc is drawn flat and squashed by TILT, so a CSS rotation
    of it looks like a tilted galaxy turning.
    """
    g = galaxy_cfg(cfg)
    intro = bool(g["intro"])
    spin = float(g["spin_seconds"] or 0)
    angles = orbit_angles(spin)
    days, total = data["days"], data["total"]
    n = len(days)
    counts = [c for _, c in days]
    active = sorted(c for c in counts if c)
    ms = max_stars(active)
    tint = bool(g["regions"]["tint"])
    regions, assigned = find_regions(cfg, data, g)
    region_of = {r["j"] for r in regions}
    pos = [day_position(i, n, d) for i, (d, _) in enumerate(days)]
    star = INK["star"]

    def color(j):
        return INK["tints"][j % len(INK["tints"])] if tint else star

    back, disc, front = [], [], []

    # Panel and the distant stars behind everything.
    back.append(f'<rect x=".5" y=".5" width="{W - 1}" height="{GH - 1}" '
                f'rx="12" fill="{SPACE}" stroke="{t["line"]}"/>')
    back.append(starfield(intro or spin))

    # Core bulge: round glow (a bulge is not flat, so it is not tilted).
    back.append(f'<g fill="{star}">' + "".join(
        f'<ellipse cx="{GCX}" cy="{GCY}" rx="{r}" ry="{r * .82:.1f}" '
        f'fill-opacity="{op}"/>'
        for r, op in bulge_layers()) + "</g>")

    # Disc: arm haze and dust lanes as wide faint strokes along each arm.
    defs = "".join(f'<path id="arm{a}" d="{spiral_path(a)}"/>'
                   f'<path id="lane{a}" d="{spiral_path(a, -8)}"/>'
                   for a in (0, 1))
    for a in (0, 1):
        for width, op in ((64, .008), (50, .01), (38, .013), (28, .017),
                          (19, .022), (11, .028), (5, .035)):
            disc.append(f'<use href="#arm{a}" fill="none" stroke="{star}" '
                        f'stroke-width="{width}" stroke-opacity="{op}" '
                        f'stroke-linecap="round"/>')
        disc.append(f'<use href="#lane{a}" fill="none" stroke="{SPACE}" '
                    f'stroke-width="3.5" stroke-opacity=".45" '
                    f'stroke-linecap="round"/>')

    # Central bar, where both arms begin.
    disc.append(f'<g fill="{star}">' + "".join(
        f'<ellipse rx="{rx}" ry="{ry}" fill-opacity="{op}"/>'
        for rx, ry, op in ((44, 13, .035), (31, 8, .05), (19, 5, .08)))
        + arm_dust() + "</g>")

    # Nebulae behind each project's cluster, on the anchor's arm.
    for r in regions:
        circles = []
        for i in range(r["start"], r["end"]):
            if (i - r["anchor"]) % 4:
                continue
            x, y, rad = pos[i]
            rnd = seeded(days[i][0] + "neb")
            nx, ny = x + rnd.uniform(-4, 4), y + rnd.uniform(-4, 4)
            r0 = 10 + rad / R_MAX * 16
            circles += [f'<circle cx="{f1(nx)}" cy="{f1(ny)}" r="{f1(r0 * f)}"/>'
                        for f in (1, .8, .6, .4, .22)]
        op = .04 if tint else .02
        cls = ' class="fi"' + delay(r["end"] / n * DRAW_IN) if intro else ""
        disc.append(f'<g{cls} fill="{color(r["j"])}" fill-opacity="{op}">'
                    f'{"".join(circles)}</g>')

    # Contribution stars: one per day, brightness relative to the year.
    ranked = sorted(range(n), key=lambda i: -counts[i])
    bright = {i for i in ranked[:14] if counts[i]}
    stars = []
    for i, (d, c) in enumerate(days):
        x, y, rad = pos[i]
        cls = f' class="d a{min(DRAW_STEPS - 1, i * DRAW_STEPS // n)}"' \
            if intro else ""
        fill = ""
        j = assigned.get(i)
        if tint and j in region_of:
            fill = f' fill="{color(j)}"'
        if not c:
            stars.append(f'<circle{cls}{fill} cx="{f1(x)}" cy="{f1(y)}" '
                         f'r="0.8" fill-opacity="0.22"/>')
            continue
        q = rank_q(c, active)
        rnd = seeded(d + "scatter")
        spread = 4 + rad / R_MAX * 10
        mx = x + rnd.gauss(0, .35 * spread)
        my = y + rnd.gauss(0, .35 * spread)
        r_main = .9 + q ** 1.6 * 2.6
        op_main = .30 + q ** 1.6 * .65
        tw = ""
        if i in bright:
            tw = ' class="tw"' + delay(DRAW_IN + .6 + rnd.random() * 4)
        if r_main >= 1.2:
            dots = [round_star(mx, my, r_main, op_main, spin, tw)]
        else:
            dots = [f'<circle cx="{f1(mx)}" cy="{f1(my)}" r="{f1(r_main)}" '
                    f'fill-opacity="{op_main:.2f}"{tw}/>']
        scatter = [(x + rnd.gauss(0, spread), y + rnd.gauss(0, spread))
                   for _ in range(round(q * (ms - 1)))]
        # One size and brightness per day keeps a busy year under budget.
        dots.append(dots_path(scatter, round(rnd.uniform(.5, 1.3), 1),
                              round(.15 + rnd.random() * .35 * q, 2),
                              color(j) if tint and j in region_of else star))
        stars.append(f'<g{cls}{fill}>{"".join(dots)}</g>')
    disc.append(f'<g fill="{star}">{"".join(stars)}</g>')

    # Supernova ring on the busiest day.
    if g["supernova"] and active:
        b = max(range(n), key=lambda i: counts[i])
        x, y, _ = pos[b]
        start = b / n * DRAW_IN if intro else 0
        disc.append(f'<circle class="sn"{delay(start)} cx="{f1(x)}" '
                    f'cy="{f1(y)}" r="3" fill="none" stroke="{star}" '
                    f'stroke-width="1" vector-effect="non-scaling-stroke"/>')

    # Labels: "today" first, then clusters (biggest first), then milestones.
    static = []
    for k in range(min(2, len(data.get("past", [])))):
        mx = 64 if k == 0 else W - 64
        static.append((mx - 50, 14, mx + 50, 88))
    labels = []
    if g["today_marker"] and n:
        x, y, _ = pos[-1]
        fade = DRAW_IN if intro else 0
        cls = ' class="fi"' + delay(fade) if intro else ""
        disc.append(f'<g{cls}>'
                    + round_star(x, y, 2.4, 1, spin)
                    + f'<circle class="pu"{delay(fade)} cx="{f1(x)}" '
                    f'cy="{f1(y)}" r="4" fill="none" stroke="{star}" '
                    f'stroke-width="1" vector-effect="non-scaling-stroke"/>'
                    + "</g>")
        labels.append((x, y, "today", None, INK["mid"]))
    index = {d: i for i, (d, _) in enumerate(days)}
    merged, used = merge_milestones(regions, g["milestones"], index)
    for r in regions:
        x, y, _ = pos[r["anchor"]]
        line2 = f'{r["total"]:,} commits'
        if r["j"] in merged:
            line2 = f'{merged[r["j"]]} · {line2}'
        labels.append((x, y, r["name"], line2,
                       color(r["j"]) if tint else INK["fg"]))
    for k, m in enumerate(g["milestones"]):
        d = str(m.get("date", ""))
        if d not in index or k in used:
            continue
        x, y, _ = pos[index[d]]
        day = dt.date.fromisoformat(d)
        labels.append((x, y, str(m["label"]), f"{day:%b} {day.day}",
                       INK["fg"]))
    placed = []
    for k, (x, y, l1, l2, col) in enumerate(labels):
        spot = place_label(x, y, l1, l2, placed, static, angles)
        if not spot:
            print(f"  ! no room for label {l1!r}", file=sys.stderr)
            continue
        placed.append(spot)
        disc.append(label_svg(spot, l1, l2, col,
                              DRAW_IN + .2 + min(k, 5) * .1, intro, spin))

    # Past years in the top corners, newest on the left.
    for k, (year, pdays, ptotal) in enumerate(data.get("past", [])[:2]):
        mx = 64 if k == 0 else W - 64
        front.append(mini_galaxy(mx, 44, year, pdays, ptotal, intro, spin))

    # Caption.
    streak, busiest, n_active = year_stats(days)
    cls = ' class="fi"' + delay(DRAW_IN + .5) if intro else ""
    line1 = spaced(f"{total:,} · CONTRIBUTIONS · LAST 365 DAYS")
    parts = [f"longest streak {streak}d"]
    if busiest:
        parts.append("busiest month "
                     + dt.date.fromisoformat(busiest + "-01").strftime("%b"))
    parts.append(f"{n_active} active days")
    front.append(f"<g{cls}>"
                 + text(GCX, GH - 34, line1, 12, INK["mid"], "middle")
                 + text(GCX, GH - 15, " · ".join(parts), 10, INK["dim"],
                        "middle")
                 + "</g>")

    turn = ' class="sp"' if spin else ""
    body = (f"<defs>{defs}</defs>" + "".join(back)
            + f'<g transform="translate({GCX:g} {GCY:g}) scale(1 {TILT})">'
            f'<g{turn}>'
            + "".join(disc) + "</g></g>"
            + f'<circle cx="{GCX:g}" cy="{GCY:g}" r="3.2" fill="{star}"/>'
            + "".join(front))
    return svg(W, GH, body, galaxy_css(spin))


# ── other sections ───────────────────────────────────────────────────────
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


def label(s, t):
    return svg(W, 52, text(0, 34, "—  " + spaced(s.upper()).replace("   ", "     "), 12, t["dim"]))


def kv(rows: dict, t, key_w=150):
    h = len(rows) * 30 + 6
    body = ""
    for i, (k, v) in enumerate(rows.items()):
        y = 20 + i * 30
        body += text(0, y, k, 13, t["dim"]) + text(key_w, y, v, 14, t["fg"])
    return svg(W, h, body)


def planet(cx, cy, r, op, ringed, t) -> str:
    """A tiny planet lit from the upper left: body, crescent of shadow on
    the lower right and, if `ringed`, a tilted ring passing behind it."""
    clip = (f'<defs><clipPath id="body"><circle cx="{cx}" cy="{cy}" '
            f'r="{r:.2f}"/></clipPath>')
    ring_back = ring_front = ""
    if ringed:
        rw = 34
        clip += (f'<clipPath id="far"><rect x="{cx - rw}" y="{cy - rw}" '
                 f'width="{2 * rw}" height="{rw}"/></clipPath>'
                 f'<clipPath id="near"><rect x="{cx - rw}" y="{cy}" '
                 f'width="{2 * rw}" height="{rw}"/></clipPath>')
        ring = (f'<ellipse cx="{cx}" cy="{cy}" rx="{r * 1.85:.2f}" '
                f'ry="{r * .5:.2f}" fill="none" stroke="{t["star"]}" '
                f'stroke-width="1.1" stroke-opacity=".75"')
        turn = f'transform="rotate(-20 {cx} {cy})"'
        ring_back = f'<g {turn}>{ring} clip-path="url(#far)"/></g>'
        ring_front = f'<g {turn}>{ring} clip-path="url(#near)"/></g>'
    clip += "</defs>"
    return (clip + ring_back
            + f'<g opacity="{op}"><circle cx="{cx}" cy="{cy}" r="{r:.2f}" '
            f'fill="{t["star"]}"/>'
            f'<circle cx="{cx + r * .55:.2f}" cy="{cy + r * .45:.2f}" '
            f'r="{r * 1.05:.2f}" fill="{t["bg"]}" fill-opacity=".55" '
            f'clip-path="url(#body)"/></g>' + ring_front)


def project_row(i, p, commits, max_commits, last, t, ringed=False):
    linked = bool(p.get("repo"))
    h = 54
    if commits:
        r = (2 + 4 * math.sqrt(commits / max_commits)) * 1.35
        op = 1
    else:
        r, op = 3.2, .55
    body = text(0, 32, f"{i:02d}", 12, t["dim"])
    body += planet(50, 27.5, r, op, ringed and bool(commits), t)
    body += (f'<text x="70" y="32" font-size="15" fill="{t["fg"]}" '
             f'style="white-space:pre">'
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
    return svg(w, h, body)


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


def render(cfg: dict, data: dict) -> dict[str, str]:
    """Every output file as {relative path: content}. Pure: no I/O."""
    files: dict[str, str] = {}
    max_c = max([c for c in data["commits"] if c] or [1])

    def write(name, fn):
        for theme, t in THEMES.items():
            files[f"assets/{name}-{theme}.svg"] = fn(t)

    md = ["<!-- Generated by scripts/galaxy.py from galaxy.yml. "
          "Edit galaxy.yml, not this file. -->", "",
          '<div align="center">', "",
          picture("header", f'{cfg["name"]} - {cfg["tagline"]}'), ""]
    write("header", lambda t: header(cfg, t))

    links = cfg.get("links") or []
    if links:
        chips = []
        for i, l in enumerate(links):
            name = f"link-{i}"
            write(name, lambda t, l=l, i=i: link_chip(l["label"], i == 0, t))
            chips.append(f'<a href="{escape(l["url"])}">'
                         f'{picture(name, l["label"], None)}</a>')
        md += ["".join(chips), ""]
    md += ["<br>", ""]

    write("spiral", lambda t: galaxy(cfg, data, t))
    md += [picture("spiral", f"{data['total']:,} contributions in the last "
                   "year, drawn as a spiral galaxy"), "", "</div>", ""]

    def section(key, title, fn):
        write(f"label-{key}", lambda t: label(title, t))
        write(key, fn)
        md.extend([picture(f"label-{key}", title),
                   picture(key, title), ""])

    if cfg.get("about"):
        section("about", "about", lambda t: kv(cfg["about"], t))

    projects = cfg.get("projects") or []
    if projects:
        write("label-work", lambda t: label("selected work", t))
        md.append(picture("label-work", "Selected work"))
        # Only the project with the most commits wears a ring.
        known = [(c, -k) for k, c in enumerate(data["commits"]) if c]
        ring_k = -max(known)[1] if known else None
        for i, p in enumerate(projects, 1):
            name = f"project-{i:02d}"
            c = data["commits"][i - 1]
            write(name, lambda t, i=i, p=p, c=c: project_row(
                i, p, c, max_c, i == len(projects), t, i - 1 == ring_k))
            pic = picture(name, p["name"] + " - " + p["desc"])
            md.append(f'<a href="https://github.com/{p["repo"]}">{pic}</a>'
                      if p.get("repo") else pic)
        md.append("")

    if cfg.get("stack"):
        section("stack", "stack", lambda t: lines(cfg["stack"], t, color="mid"))

    ms = cfg.get("missions") or []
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

    if cfg.get("now"):
        section("now", "now", lambda t: kv(cfg["now"], t, key_w=120))

    if cfg.get("field_notes"):
        section("notes", "field notes",
                lambda t: lines(cfg["field_notes"], t, prefix="›  ", size=13))

    if cfg.get("footer"):
        write("footer", lambda t: footer(cfg, t))
        md += ["<br>", "", picture("footer", cfg["footer"]), ""]

    files["README.md"] = "\n".join(md)
    return files


def main(argv: list[str]):
    cfg = yaml.safe_load((ROOT / "galaxy.yml").read_text(encoding="utf-8"))
    token = os.environ.get("GITHUB_TOKEN", "")
    if "--demo" in argv or not token:
        if "--demo" not in argv:
            print("No GITHUB_TOKEN set, using demo data.", file=sys.stderr)
        nxt = argv[argv.index("--demo") + 1:] if "--demo" in argv else []
        kind = nxt[0] if nxt and nxt[0] in ("sparse", "heavy") else "demo"
        data = demo_data(cfg, kind)
    else:
        data = real_data(cfg, token)

    files = render(cfg, data)
    ASSETS.mkdir(exist_ok=True)
    for old in ASSETS.glob("*.svg"):
        old.unlink()
    for path, content in files.items():
        (ROOT / path).write_text(content, encoding="utf-8")
    print(f"Wrote README.md and {len(files) - 1} SVGs "
          f"({data['total']} contributions).")


if __name__ == "__main__":
    main(sys.argv[1:])
