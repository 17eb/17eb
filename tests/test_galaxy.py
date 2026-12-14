import datetime as dt
import math
import re
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import galaxy as g  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TODAY = dt.date(2026, 12, 4)


@pytest.fixture
def cfg():
    return yaml.safe_load((ROOT / "galaxy.yml").read_text(encoding="utf-8"))


def test_rank_q_is_monotonic_and_bounded():
    active = sorted([1, 1, 2, 3, 3, 3, 8, 20])
    qs = [g.rank_q(c, active) for c in (1, 2, 3, 8, 20)]
    assert qs == sorted(qs)
    assert all(0 < q < 1 for q in qs)
    assert g.rank_q(0, active) == 0


def test_rank_q_is_relative_to_the_year():
    # The same count is bright in a quiet year and dim in a busy one.
    assert g.rank_q(5, [1, 1, 2, 5]) > g.rank_q(5, [5, 20, 30, 40])


@pytest.mark.parametrize("active,expected", [
    ([], 1), ([1], 2), ([1, 1, 1], 2), ([15] * 9, 6), ([500] * 9, 7)])
def test_max_stars_is_clamped(active, expected):
    assert g.max_stars(active) == expected


def test_day_position_is_deterministic_and_grows_outward():
    a = g.day_position(10, 365, "2026-03-01")
    assert a == g.day_position(10, 365, "2026-03-01")
    assert g.day_position(300, 365, "2026-10-01")[2] > a[2]


def test_best_window_and_anchor():
    counts = [0, 1, 0, 0, 5, 9, 1, 0, 0, 2]
    assert g.best_window(counts, 3) == (4, 7)
    assert g.anchor_day(counts, 4, 7) == 5
    assert g.best_window([0, 0, 0], 2) is None
    assert g.best_window([3], 21) == (0, 1)


def test_assign_days_picks_busiest_project_and_breaks_ties_by_order():
    repo_days = {"a/x": {"d1": 2, "d2": 1}, "a/y": {"d1": 2, "d2": 4}}
    got = g.assign_days(["d1", "d2", "d3"], ["a/x", "a/y"], repo_days)
    assert got == {0: 0, 1: 1}


def test_project_turns_the_disc_and_tilts_it():
    # Unturned: a disc point keeps its x and is squashed in y.
    assert g.project(100, 50) == (g.GCX + 100, g.GCY + 50 * g.TILT)
    # A quarter turn in the spin direction (CSS rotate(-90deg)).
    x, y = g.project(100, 0, 90)
    assert x == pytest.approx(g.GCX) and y == pytest.approx(g.GCY - 100 * g.TILT)


def test_place_label_stays_clear_through_the_whole_turn():
    angles = g.orbit_angles(360)
    assert len(angles) == 36
    placed = []
    for k in range(10):
        x, y, _ = g.day_position(120 + 20 * k, 365, f"2026-06-{k + 1:02d}")
        spot = g.place_label(x, y, f"Project {k}", "12 commits", placed,
                             (), angles)
        if spot is None:
            continue
        for a_i, box in enumerate(spot["boxes"]):
            assert g.MARGIN <= box[0] and box[2] <= g.W - g.MARGIN
            assert g.MARGIN <= box[1] and box[3] <= g.CAPTION_TOP
            for other in placed:
                assert not g.boxes_overlap(box, other["boxes"][a_i])
                assert not any(g._in_box(pt, box)
                               for pt in other["leads"][a_i])
        placed.append(spot)
    assert len(placed) >= 5


def test_milestone_on_a_cluster_shares_its_label():
    regions = [dict(j=1, start=10, end=31, anchor=20)]
    index = {"d18": 18, "d40": 40}
    ms = [{"date": "d18", "label": "Hack"}, {"date": "d40", "label": "Far"}]
    assert g.merge_milestones(regions, ms, index) == ({1: "Hack"}, {0})


@pytest.mark.parametrize("kind", ["sparse", "demo", "heavy"])
def test_every_label_finds_room(cfg, kind, capsys):
    g.render(cfg, g.demo_data(cfg, kind, TODAY))
    assert "no room for label" not in capsys.readouterr().err


def test_find_regions_respects_min_commits(cfg):
    data = g.demo_data(cfg, "demo", TODAY)
    gc = g.galaxy_cfg(cfg)
    names = {r["name"] for r in g.find_regions(cfg, data, gc)[0]}
    assert {"PhilBERT", "AgriChat", "COBOL Bridge"} <= names
    gc["regions"]["min_commits"] = 10 ** 6
    assert g.find_regions(cfg, data, gc)[0] == []


def test_year_stats():
    days = [("2026-01-30", 1), ("2026-01-31", 2), ("2026-02-01", 0),
            ("2026-02-02", 9), ("2026-02-03", 1), ("2026-02-04", 1)]
    assert g.year_stats(days) == (3, "2026-02", 5)


@pytest.mark.parametrize("kind", ["sparse", "demo", "heavy"])
def test_every_svg_stays_under_150kb(cfg, kind):
    files = g.render(cfg, g.demo_data(cfg, kind, TODAY))
    for path, content in files.items():
        assert len(content.encode()) < 150_000, path


def test_render_is_deterministic(cfg):
    a = g.render(cfg, g.demo_data(cfg, "demo", TODAY))
    b = g.render(cfg, g.demo_data(cfg, "demo", TODAY))
    assert a == b


def test_every_text_keeps_repeated_spaces(cfg):
    files = g.render(cfg, g.demo_data(cfg, "demo", TODAY))
    for path, content in files.items():
        if path.endswith(".svg"):
            for tag in re.findall(r"<text [^>]*>", content):
                assert "white-space:pre" in tag, path


def test_spin_and_counter_spin_share_one_duration(cfg):
    svg = g.render(cfg, g.demo_data(cfg, "demo", TODAY))[
        "assets/spiral-dark.svg"]
    spin = re.search(r"\.sp\{animation:sp ([\d.]+)s", svg).group(1)
    back = re.search(r"\.cs\{animation:cs ([\d.]+)s", svg).group(1)
    assert spin == back == f"{cfg['galaxy']['spin_seconds']:g}"
    assert "rotate(-360deg)" in svg and "rotate(360deg)" in svg
    assert 'class="sp"' in svg and 'class="cs"' in svg


def test_reduced_motion_stops_every_animation(cfg):
    svg = g.render(cfg, g.demo_data(cfg, "demo", TODAY))[
        "assets/spiral-dark.svg"]
    rule = re.search(r"prefers-reduced-motion:reduce\)\{([^}]*)\{", svg)
    stopped = set(rule.group(1).split(","))
    animated = set(re.findall(r"(\.[a-z0-9]+)\{animation:", svg))
    assert animated <= stopped


def test_spin_can_be_turned_off(cfg):
    cfg["galaxy"]["spin_seconds"] = 0
    svg = g.render(cfg, g.demo_data(cfg, "demo", TODAY))[
        "assets/spiral-dark.svg"]
    assert "rotate(" not in svg and 'class="cs"' not in svg


def test_galaxy_sits_in_a_dark_panel_in_both_themes(cfg):
    files = g.render(cfg, g.demo_data(cfg, "demo", TODAY))
    for theme in ("dark", "light"):
        assert f'fill="{g.SPACE}"' in files[f"assets/spiral-{theme}.svg"]


def test_only_the_busiest_project_wears_a_ring(cfg):
    files = g.render(cfg, g.demo_data(cfg, "demo", TODAY))
    rows = {k: v for k, v in files.items()
            if "/project-" in k and k.endswith("-dark.svg")}
    ringed = [k for k, v in rows.items() if 'clipPath id="far"' in v]
    assert ringed == ["assets/project-02-dark.svg"]  # COBOL Bridge: 140
    assert all('clipPath id="body"' in v for v in rows.values())


def test_missions_row_has_no_gaps_and_rounds_width_down(cfg):
    md = g.render(cfg, g.demo_data(cfg, "demo", TODAY))["README.md"]
    row = next(l for l in md.splitlines() if "mission-0" in l)
    assert "> <" not in row and ">\n<" not in row
    pct = math.floor(10000 / len(cfg["missions"])) / 100
    assert f'width="{pct}%"' in row


def test_links_only_where_repos_exist(cfg):
    md = g.render(cfg, g.demo_data(cfg, "demo", TODAY))["README.md"]
    hrefs = set(re.findall(r'href="([^"]+)"', md))
    for p in cfg["projects"]:
        linked = f"https://github.com/{p.get('repo')}" in hrefs
        assert linked == bool(p.get("repo"))


def test_minimal_config_renders():
    cfg = {"username": "x", "name": "X", "tagline": "t",
           "projects": [{"name": "A", "desc": "d"}]}
    files = g.render(cfg, g.demo_data(cfg, "demo", TODAY))
    assert "assets/spiral-dark.svg" in files
    assert "missions" not in files["README.md"]


def test_no_em_dashes_in_generated_readme(cfg):
    md = g.render(cfg, g.demo_data(cfg, "demo", TODAY))["README.md"]
    assert "\u2014" not in md

