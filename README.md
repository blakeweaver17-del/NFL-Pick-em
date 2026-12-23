# NFL Pick'em Tracker

Static GitHub Pages tracker for a weekly NFL against-the-spread pool.

The site reads four data files:

- `config.json` — `currentWeek` and `seasonYear` (for example `"2026-27"`)
- `picks.csv` — each week's 10 pool games, Wednesday `.5` spreads, player picks, and tiebreakers
- `results.csv` — the ATS-covering team for each pool game
- `index.html` — standings, weekly grades, and the season leaderboard

`index.html` compares a player's pick to `results.csv` after stripping the spread and normalizing a few team aliases. `L.V. Raiders` and `Las Vegas` both match, which is why Week 6 can list `Las Vegas` while other weeks use `L.V. Raiders`.

## Automatic ATS updates

`scripts/update_results.py` fills in `results.csv` after games finish so winners no longer have to be typed by hand.

The script:

1. Reads `currentWeek` and `seasonYear` from `config.json`
2. Parses that week's 10 matchups and the exact static spreads from `picks.csv`
3. Fetches ESPN's public NFL scoreboard for the regular-season week and start year (`"2026-27"` → `2026`)
4. Grades only completed games against those pool spreads
5. Writes the covering team name using the same strings as `picks.csv` (`N.Y. Giants`, `L.A. Rams`, `L.V. Raiders`, and so on)
6. Updates only the target week's row and leaves every other week unchanged

In-progress, unplayed, postponed, or unmatched games stay blank. The pool uses `.5` spreads, so a push should not happen; if one does, that game is left blank. `picks.csv` and `config.json` are never modified.

`config.json`'s `currentWeek` is the week the scheduled job updates. After a week is fully graded, bump `currentWeek` when the next week's picks are added.

### Run it locally

```bash
python3 scripts/update_results.py --dry-run
python3 scripts/update_results.py --week 15 --dry-run
python3 scripts/update_results.py --week 15
```

`--dry-run` prints each game's score, spread, ATS winner, and the current `results.csv` value without writing the file.

### GitHub Actions

`.github/workflows/update-results.yml` runs the script eight times a week, once after each game block has ended (Thursday night, Friday afternoon/evening holiday slots, Saturday late-season games, Sunday afternoon/late/night, and Monday night). It can also be started from the Actions tab.

Manual runs accept optional **week** and **dry_run** inputs. When `results.csv` changes, the workflow commits and pushes as `github-actions[bot]`. No-op runs exit without a commit.
