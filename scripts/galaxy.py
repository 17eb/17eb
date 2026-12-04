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
                 line="#21262d", star="#ffffff",
                 tints=["#AFA9EC", "#85B7EB", "#5DCAA5",
                        "#F0997B", "#FAC775", "#ED93B1"]),
    "light": dict(fg="#1f2328", mid="#59636e", dim="#8c959f",
                  line="#d8dee4", star="#1f2328",
                  tints=["#534AB7", "#185FA5", "#0F6E56",
                         "#993C1D", "#854F0B", "#993556"]),
}

# Galaxy geometry (screen space; no scaled groups, so stars stay round).
GH, GCX, GCY = 520, W / 2, 245
R_MAX = 300
TILT = 0.58
DRAW_IN = 4.2          # seconds for the draw-in to reach today
LABEL_BOTTOM = GH - 52  # labels stay above the caption

GALAXY_DEFAULTS = {
    "intro": True,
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
    """Screen position (x, y), radius and pre-tilt offsets for day i of n."""
    rnd = seeded(date)
    th = i / n * 7 + (i % 2) * math.pi
    rad = 10 + i / n * R_MAX
    ox = math.cos(th) * rad + (rnd.random() - .5) * 7
    oy = math.sin(th) * rad + (rnd.random() - .5) * 7
    return GCX + ox, GCY + oy * TILT, rad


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


def place_label(x, y, line1, line2, placed, bounds=(0, 0, W, LABEL_BOTTOM)):
    """Find a spot for a two-line label on a radial leader from (x, y).

    Tries outward first (34 px, then +18 px up to 6 times), then inward.
    Returns dict(ex, ey, right, box) or None; the caller appends `box` to
    `placed` once it draws the label.
    """
    ux, uy = x - GCX, y - GCY
    norm = math.hypot(ux, uy)
    ux, uy = (ux / norm, uy / norm) if norm > 1 else (1.0, 0.0)
    bw = max(len(line1) * 7, len(line2) * 6) + 6
    for sign in (1, -1):
        dx, dy = ux * sign, uy * sign
        for k in range(7):
            length = 34 + 18 * k
            ex, ey = x + dx * length, y + dy * length
            right = dx >= 0
            x0 = ex if right else ex - bw
            box = (x0, ey - 13, x0 + bw, ey + 16)
            inside = (box[0] >= bounds[0] and box[1] >= bounds[1] and
                      box[2] <= bounds[2] and box[3] <= bounds[3])
            if inside and not any(boxes_overlap(box, b) for b in placed):
                return dict(ex=ex, ey=ey, right=right, box=box,
                            sx=x + dx * 4, sy=y + dy * 4)
    return None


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
GALAXY_CSS = (
    ".d{animation:din .6s ease-out both;transform-box:fill-box;"
    "transform-origin:center}"
    "@keyframes din{from{opacity:0;transform:scale(3)}"
    "to{opacity:1;transform:scale(1)}}"
    ".tw{animation:tw 4s ease-in-out infinite}"
    "@keyframes tw{50%{opacity:.2}}"
    ".fi{animation:fi 1.2s ease-out both}"
    "@keyframes fi{from{opacity:0}to{opacity:1}}"
    ".sn,.pu{opacity:0;transform-box:fill-box;transform-origin:center}"
    ".sn{animation:sn 2.6s ease-out infinite}"
    "@keyframes sn{from{opacity:.9;transform:scale(1)}"
    "to{opacity:0;transform:scale(12)}}"
    ".pu{animation:pu 2s ease-out infinite}"
    "@keyframes pu{from{opacity:.8;transform:scale(1)}"
    "to{opacity:0;transform:scale(4)}}"
    "@media (prefers-reduced-motion:reduce){"
    ".d,.tw,.fi,.sn,.pu{animation:none}}"
)


def delay(s: float) -> str:
    return f' style="animation-delay:{s:.2f}s"'


def mini_galaxy(mx, my, year, days, total, t, intro):
    """A small faint spiral for a past year, with a `2025 · 212` caption."""
    counts = [c for _, c in days]
    buckets = [sum(counts[k * len(counts) // 120:(k + 1) * len(counts) // 120])
               for k in range(120)]
    active = sorted(b for b in buckets if b)
    dots = []
    for k, b in enumerate(buckets):
        th = k / 120 * 5 + (k % 2) * math.pi
        rad = 3 + k / 120 * 40
        op = .12 + .55 * rank_q(b, active) if b else .1
        dots.append(f'<circle cx="{mx + math.cos(th) * rad:.1f}" '
                    f'cy="{my + math.sin(th) * rad * .5:.1f}" r="0.6" '
                    f'fill-opacity="{op:.2f}"/>')
    cls = ' class="fi"' + delay(DRAW_IN + .2) if intro else ""
    return (f'<g{cls} fill="{t["star"]}">{"".join(dots)}'
            + text(mx, my + 36, f"{year} · {total:,}", 10, t["dim"], "middle")
            + "</g>")


def label_svg(spot, line1, line2, color, t, fade_at, intro):
    s = 1 if spot["right"] else -1
    anchor = "start" if spot["right"] else "end"
    cls = ' class="fi"' + delay(fade_at) if intro else ""
    return (f'<g{cls}><line x1="{spot["sx"]:.1f}" y1="{spot["sy"]:.1f}" '
            f'x2="{spot["ex"]:.1f}" y2="{spot["ey"]:.1f}" '
            f'stroke="{t["dim"]}" stroke-width="0.6"/>'
            + text(spot["ex"] + 4 * s, spot["ey"] - 1, line1, 11, color, anchor)
            + text(spot["ex"] + 4 * s, spot["ey"] + 12, line2, 10, t["dim"],
                   anchor)
            + "</g>")


def galaxy(cfg, data, t):
    g = galaxy_cfg(cfg)
    intro = bool(g["intro"])
    days, total = data["days"], data["total"]
    n = len(days)
    counts = [c for _, c in days]
    active = sorted(c for c in counts if c)
    ms = max_stars(active)
    tint = bool(g["regions"]["tint"])
    regions, assigned = find_regions(cfg, data, g)
    region_of = {r["j"] for r in regions}
    pos = [day_position(i, n, d) for i, (d, _) in enumerate(days)]

    def color(j):
        return t["tints"][j % len(t["tints"])] if tint else t["star"]

    body = []
    placed = []

    # Past years, newest top-left, then top-right.
    for k, (year, pdays, ptotal) in enumerate(data.get("past", [])[:2]):
        mx = 64 if k == 0 else W - 64
        body.append(mini_galaxy(mx, 40, year, pdays, ptotal, t, intro))
        placed.append((mx - 48, 14, mx + 48, 82))

    # Nebulae behind the stars, on the anchor's arm so the haze sits
    # around the cluster rather than on the opposite side of the disc.
    for r in regions:
        circles = []
        for i in range(r["start"], r["end"]):
            if (i - r["anchor"]) % 4:
                continue
            x, y, rad = pos[i]
            rnd = seeded(days[i][0] + "neb")
            nx, ny = x + rnd.uniform(-4, 4), y + rnd.uniform(-3, 3)
            r0 = 10 + rad / R_MAX * 16
            # Concentric layers so each puff fades out from its centre.
            circles += [f'<circle cx="{nx:.1f}" cy="{ny:.1f}" r="{r0 * f:.1f}"/>'
                        for f in (1, .8, .6, .4, .22)]
        # Five layers at this opacity peak near the spec's 0.035 * 3 stack.
        op = .04 if tint else .02
        cls = ' class="fi"' + delay(r["end"] / n * DRAW_IN) if intro else ""
        body.append(f'<g{cls} fill="{color(r["j"])}" fill-opacity="{op}">'
                    f'{"".join(circles)}</g>')

    # Stars.
    ranked = sorted(range(n), key=lambda i: -counts[i])
    bright = {i for i in ranked[:14] if counts[i]}
    stars = []
    for i, (d, c) in enumerate(days):
        x, y, rad = pos[i]
        attrs = (' class="d"' + delay(i / n * DRAW_IN)) if intro else ""
        j = assigned.get(i)
        if tint and j in region_of:
            attrs += f' fill="{color(j)}"'
        if not c:
            stars.append(f'<g{attrs}><circle cx="{x:.1f}" cy="{y:.1f}" '
                         f'r="0.8" fill-opacity="0.22"/></g>')
            continue
        q = rank_q(c, active)
        rnd = seeded(d + "scatter")
        spread = 4 + rad / R_MAX * 10
        mx = x + rnd.gauss(0, .35 * spread)
        my = y + rnd.gauss(0, .35 * spread) * TILT
        tw = ""
        if i in bright:
            tw = ' class="tw"' + delay(DRAW_IN + .6 + rnd.random() * 4)
        dots = [f'<circle cx="{mx:.1f}" cy="{my:.1f}" '
                f'r="{.9 + q ** 1.6 * 2.6:.1f}" '
                f'fill-opacity="{.30 + q ** 1.6 * .65:.2f}"{tw}/>']
        for _ in range(round(q * (ms - 1))):
            dots.append(f'<circle cx="{x + rnd.gauss(0, spread):.1f}" '
                        f'cy="{y + rnd.gauss(0, spread) * TILT:.1f}" '
                        f'r="{rnd.uniform(.5, 1.4):.1f}" '
                        f'fill-opacity="{.15 + rnd.random() * .35 * q:.2f}"/>')
        stars.append(f'<g{attrs}>{"".join(dots)}</g>')
    body.append(f'<g fill="{t["star"]}">{"".join(stars)}</g>')
    body.append(f'<circle cx="{GCX}" cy="{GCY}" r="4" fill="{t["star"]}"/>')

    # Supernova on the best day.
    if g["supernova"] and active:
        b = max(range(n), key=lambda i: counts[i])
        x, y, _ = pos[b]
        start = b / n * DRAW_IN if intro else 0
        body.append(f'<circle class="sn"{delay(start)} cx="{x:.1f}" '
                    f'cy="{y:.1f}" r="3" fill="none" stroke="{t["star"]}" '
                    f'stroke-width="1" vector-effect="non-scaling-stroke"/>')

    # Today marker: solid dot, pulse ring and the word "today".
    if g["today_marker"] and n:
        x, y, _ = pos[-1]
        ux, uy = x - GCX, y - GCY
        norm = math.hypot(ux, uy) or 1
        tx, ty = x + ux / norm * 14, y + uy / norm * 14
        right = ux >= 0
        tw_ = 5 * 6 + 4
        x0 = tx if right else tx - tw_
        placed.append((x0, ty - 10, x0 + tw_, ty + 4))
        cls = ' class="fi"' + delay(DRAW_IN) if intro else ""
        body.append(
            f'<g{cls}><circle cx="{x:.1f}" cy="{y:.1f}" r="2.4" '
            f'fill="{t["star"]}"/>'
            f'<circle class="pu"{delay(DRAW_IN if intro else 0)} '
            f'cx="{x:.1f}" cy="{y:.1f}" r="4" fill="none" '
            f'stroke="{t["star"]}" stroke-width="1" '
            f'vector-effect="non-scaling-stroke"/>'
            + text(tx, ty, "today", 10, t["mid"],
                   "start" if right else "end") + "</g>")

    # Region and milestone labels.
    labels = []
    for r in regions:
        x, y, _ = pos[r["anchor"]]
        labels.append((x, y, r["name"], f'{r["total"]:,} commits',
                       t["tints"][r["j"] % 6] if tint else t["fg"]))
    index = {d: i for i, (d, _) in enumerate(days)}
    for m in g["milestones"]:
        d = str(m.get("date", ""))
        if d not in index:
            continue
        x, y, _ = pos[index[d]]
        day = dt.date.fromisoformat(d)
        labels.append((x, y, str(m["label"]), f"{day:%b} {day.day}", t["fg"]))
    for k, (x, y, l1, l2, col) in enumerate(labels):
        spot = place_label(x, y, l1, l2, placed)
        if not spot:
            print(f"  ! no room for label {l1!r}", file=sys.stderr)
            continue
        placed.append(spot["box"])
        body.append(label_svg(spot, l1, l2, col, t,
                              DRAW_IN + .2 + min(k, 5) * .1, intro))

    # Caption.
    streak, busiest, n_active = year_stats(days)
    cls = ' class="fi"' + delay(DRAW_IN + .5) if intro else ""
    line1 = spaced(f"{total:,} · CONTRIBUTIONS · LAST 365 DAYS")
    parts = [f"longest streak {streak}d"]
    if busiest:
        parts.append("busiest month "
                     + dt.date.fromisoformat(busiest + "-01").strftime("%b"))
    parts.append(f"{n_active} active days")
    body.append(f"<g{cls}>"
                + text(GCX, GH - 30, line1, 12, t["mid"], "middle")
                + text(GCX, GH - 10, " · ".join(parts), 10, t["dim"], "middle")
                + "</g>")
    return svg(W, GH, "".join(body), GALAXY_CSS)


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
        for i, p in enumerate(projects, 1):
            name = f"project-{i:02d}"
            c = data["commits"][i - 1]
            write(name, lambda t, i=i, p=p, c=c: project_row(
                i, p, c, max_c, i == len(projects), t))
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
