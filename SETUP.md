# Setting up the galaxy profile

1. **Create your profile repo.** On GitHub, make a public repo named exactly `17eb`. GitHub shows its README on your profile page.
2. **Copy these files in.** Put `galaxy.yml`, `scripts/`, `.github/` and `assets/` at the root of the repo, then commit and push.
3. **Edit `galaxy.yml`.** Each project's `repo` is its exact `owner/name` on GitHub; leave it out for work without a public repo. Mission links can point to each hackathon's repo.
4. **Let the Action run.** The push starts the "Update galaxy profile" workflow. It pulls your real contributions, redraws every SVG, rewrites `README.md` and commits it. After that it runs every night at 00:17 Manila time. To run it by hand, open the Actions tab and choose "Run workflow".

## Optional

- **Private contributions.** The built-in token only sees public activity. To include private work, create a classic personal access token with the `read:user` scope (add `repo` for private commit counts) and save it as a repo secret named `GALAXY_TOKEN`.
- **Preview locally.** Run `pip install pyyaml` and then `python scripts/galaxy.py --demo` to build everything from made-up data without a token. Add `sparse` or `heavy` after `--demo` to see a quiet or a very busy year.
- **Tests.** Run `pip install pytest` and then `python -m pytest -q`. The Action runs them before every rebuild, so a broken change never reaches the profile.
- **Tune the galaxy.** The `galaxy` block in `galaxy.yml` turns the draw-in, project clusters, busiest-day ring, today marker and past years on or off. `spin_seconds` sets how long one turn takes (0 keeps it still). `regions.min_commits` sets how many public commits a project needs in the last year before its cluster gets a label. `milestones` adds labels on specific dates; one that lands on a project's cluster shares that cluster's label.
- **Hide a section.** Delete `field_notes` (or `missions`) from `galaxy.yml` and it disappears from the page.

Everything follows GitHub's light or dark theme automatically, except the galaxy, which always sits in its own dark panel of space.
The galaxy draws itself in from the centre to today, then turns slowly while its busiest days twinkle.
Its labels ride along with their star clusters and stay upright.
All animation switches off for visitors who have reduced motion turned on.
