#!/usr/bin/env python3
"""Grade completed NFL games against the pool's static spreads and update results.csv.

Reads matchups and Wednesday .5 spreads from picks.csv, fetches ESPN's public
scoreboard, and writes ATS-covering team names for one week. Uses only the
Python standard library.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"
PICKS_PATH = ROOT / "picks.csv"
RESULTS_PATH = ROOT / "results.csv"

ESPN_SCOREBOARD = (
    "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard"
    "?seasontype=2&week={week}&dates={year}"
)
USER_AGENT = "NFL-Pick-em-results-updater/1.0"
GAME_COUNT = 10
RESULTS_HEADER = "Week,Game1,Game2,Game3,Game4,Game5,Game6,Game7,Game8,Game9,Game10"

SPREAD_RE = re.compile(r"^(.*?)\s+([+-]\d+(?:\.\d+)?)$")
RECORD_ROW_RE = re.compile(r"^Wins\s+\d+\s+Losses\s+\d+$", re.I)
TIEBREAKER_RE = re.compile(r"^(tiebreaker|total)\s*:", re.I)
YEAR_RE = re.compile(r"(\d{4})")

# ESPN abbreviation -> exact team string used in picks.csv / index.html matching.
ESPN_ABBR_TO_POOL = {
    "ARI": "Arizona",
    "ATL": "Atlanta",
    "BAL": "Baltimore",
    "BUF": "Buffalo",
    "CAR": "Carolina",
    "CHI": "Chicago",
    "CIN": "Cincinnati",
    "CLE": "Cleveland",
    "DAL": "Dallas",
    "DEN": "Denver",
    "DET": "Detroit",
    "GB": "Green Bay",
    "HOU": "Houston",
    "IND": "Indianapolis",
    "JAX": "Jacksonville",
    "JAC": "Jacksonville",
    "KC": "Kansas City",
    "LAC": "L.A. Chargers",
    "LAR": "L.A. Rams",
    "LV": "L.V. Raiders",
    "OAK": "L.V. Raiders",
    "MIA": "Miami",
    "MIN": "Minnesota",
    "NYG": "N.Y. Giants",
    "NYJ": "N.Y. Jets",
    "NE": "New England",
    "NO": "New Orleans",
    "PHI": "Philadelphia",
    "PIT": "Pittsburgh",
    "SF": "San Francisco",
    "SEA": "Seattle",
    "TB": "Tampa Bay",
    "TEN": "Tennessee",
    "WSH": "Washington",
    "WAS": "Washington",
}

ESPN_NAME_TO_POOL = {
    "Arizona Cardinals": "Arizona",
    "Atlanta Falcons": "Atlanta",
    "Baltimore Ravens": "Baltimore",
    "Buffalo Bills": "Buffalo",
    "Carolina Panthers": "Carolina",
    "Chicago Bears": "Chicago",
    "Cincinnati Bengals": "Cincinnati",
    "Cleveland Browns": "Cleveland",
    "Dallas Cowboys": "Dallas",
    "Denver Broncos": "Denver",
    "Detroit Lions": "Detroit",
    "Green Bay Packers": "Green Bay",
    "Houston Texans": "Houston",
    "Indianapolis Colts": "Indianapolis",
    "Jacksonville Jaguars": "Jacksonville",
    "Kansas City Chiefs": "Kansas City",
    "Los Angeles Chargers": "L.A. Chargers",
    "LA Chargers": "L.A. Chargers",
    "Los Angeles Rams": "L.A. Rams",
    "LA Rams": "L.A. Rams",
    "Las Vegas Raiders": "L.V. Raiders",
    "Oakland Raiders": "L.V. Raiders",
    "Miami Dolphins": "Miami",
    "Minnesota Vikings": "Minnesota",
    "New York Giants": "N.Y. Giants",
    "NY Giants": "N.Y. Giants",
    "New York Jets": "N.Y. Jets",
    "NY Jets": "N.Y. Jets",
    "New England Patriots": "New England",
    "New Orleans Saints": "New Orleans",
    "Philadelphia Eagles": "Philadelphia",
    "Pittsburgh Steelers": "Pittsburgh",
    "San Francisco 49ers": "San Francisco",
    "Seattle Seahawks": "Seattle",
    "Tampa Bay Buccaneers": "Tampa Bay",
    "Tennessee Titans": "Tennessee",
    "Washington Commanders": "Washington",
    "Washington Football Team": "Washington",
}

# Same aliases index.html applies before comparing picks to results.
INDEX_TEAM_NORMALIZATIONS = {
    "Detriot": "Detroit",
    "L.V. Raiders": "Las Vegas",
    "Tampa": "Tampa Bay",
    "L.A. Chargers:": "L.A. Chargers",
    "Dallas+3.5": "Dallas",
    "Las Vegas": "Las Vegas",
}

# Canonical picks.csv spellings used when matching ESPN games.
PICK_TEAM_ALIASES = {
    "Detriot": "Detroit",
    "Tampa": "Tampa Bay",
    "Las Vegas": "L.V. Raiders",
    "L.A. Chargers:": "L.A. Chargers",
}

FINAL_STATUSES = {"STATUS_FINAL", "STATUS_FINAL_OVERTIME"}
INCOMPLETE_STATUSES = {
    "STATUS_SCHEDULED",
    "STATUS_IN_PROGRESS",
    "STATUS_HALFTIME",
    "STATUS_END_PERIOD",
    "STATUS_DELAYED",
    "STATUS_RAIN_DELAY",
    "STATUS_SUSPENDED",
    "STATUS_POSTPONED",
    "STATUS_CANCELED",
    "STATUS_CANCELLED",
}


def clean_cell(value: str) -> str:
    return (value or "").replace("\ufeff", "").strip()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Update results.csv with ATS winners for completed NFL games."
    )
    parser.add_argument(
        "--week",
        type=int,
        help="NFL week to grade (defaults to config.json currentWeek)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print graded winners without writing results.csv",
    )
    return parser.parse_args(argv)


def load_config() -> dict:
    with CONFIG_PATH.open(encoding="utf-8") as handle:
        config = json.load(handle)
    if "currentWeek" not in config or "seasonYear" not in config:
        raise SystemExit("config.json must include currentWeek and seasonYear")
    return config


def season_start_year(season_year: str) -> int:
    match = YEAR_RE.search(str(season_year))
    if not match:
        raise SystemExit(f"Could not parse a season start year from {season_year!r}")
    return int(match.group(1))


def parse_pick(cell: str) -> tuple[str, float] | None:
    text = clean_cell(cell)
    if not text:
        return None
    match = SPREAD_RE.match(text)
    if not match:
        return None
    team = clean_cell(match.group(1))
    team = PICK_TEAM_ALIASES.get(team, team)
    return team, float(match.group(2))


def parse_week_matchups(week: int) -> list[dict[str, float]]:
    raw = PICKS_PATH.read_text(encoding="utf-8-sig")
    lines = [line for line in raw.replace("\r\n", "\n").split("\n") if line.strip()]
    if len(lines) < 2:
        raise SystemExit("picks.csv does not contain any weekly picks")

    headers = [clean_cell(cell) for cell in lines[0].split(",")]
    header_key = ",".join(headers)
    weeks: list[list[dict[str, float]]] = []
    current: list[dict[str, float]] = []

    def finish_week() -> None:
        if current:
            weeks.append(current.copy())

    for line in lines[1:]:
        cells = [clean_cell(cell) for cell in line.split(",")]
        if ",".join(cells) == header_key:
            finish_week()
            current = []
            continue

        nonempty = [cell for cell in cells if cell]
        if not nonempty:
            continue
        if all(RECORD_ROW_RE.match(cell) for cell in nonempty):
            continue
        if any(TIEBREAKER_RE.match(cell) for cell in cells):
            continue

        team_spreads: dict[str, list[float]] = {}
        for cell in cells:
            parsed = parse_pick(cell)
            if not parsed:
                continue
            team, spread = parsed
            team_spreads.setdefault(team, []).append(spread)

        if len(team_spreads) != 2:
            print(
                f"Warning: week block {len(weeks) + 1} game row has "
                f"{len(team_spreads)} teams; skipping row {cells[:3]!r}",
                file=sys.stderr,
            )
            continue

        matchup = {
            team: Counter(spreads).most_common(1)[0][0]
            for team, spreads in team_spreads.items()
        }
        current.append(matchup)

    finish_week()

    if week < 1 or week > len(weeks):
        raise SystemExit(
            f"Week {week} was not found in picks.csv (parsed {len(weeks)} week block(s))"
        )

    matchups = weeks[week - 1]
    if len(matchups) != GAME_COUNT:
        print(
            f"Warning: week {week} has {len(matchups)} games in picks.csv; "
            f"expected {GAME_COUNT}",
            file=sys.stderr,
        )
    return matchups


def espn_pool_name(team: dict) -> str | None:
    abbr = clean_cell(str(team.get("abbreviation") or "")).upper()
    if abbr in ESPN_ABBR_TO_POOL:
        return ESPN_ABBR_TO_POOL[abbr]
    for key in ("displayName", "shortDisplayName", "name", "location"):
        value = clean_cell(str(team.get(key) or ""))
        if value in ESPN_NAME_TO_POOL:
            return ESPN_NAME_TO_POOL[value]
        if value in ESPN_ABBR_TO_POOL.values():
            return value
    return None


def fetch_scoreboard(week: int, year: int) -> list[dict]:
    url = ESPN_SCOREBOARD.format(week=week, year=year)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.load(response)
    except urllib.error.URLError as exc:
        raise SystemExit(f"Failed to fetch ESPN scoreboard: {exc}") from exc

    games = []
    for event in payload.get("events") or []:
        competitions = event.get("competitions") or []
        if not competitions:
            continue
        competition = competitions[0]
        status = ((competition.get("status") or {}).get("type") or {})
        sides = {}
        for competitor in competition.get("competitors") or []:
            pool_name = espn_pool_name(competitor.get("team") or {})
            if not pool_name:
                continue
            score_raw = competitor.get("score")
            try:
                score = int(score_raw)
            except (TypeError, ValueError):
                score = None
            sides[pool_name] = score
        games.append(
            {
                "name": event.get("name") or event.get("shortName") or "",
                "status_name": status.get("name") or "",
                "completed": bool(status.get("completed")),
                "detail": status.get("detail") or status.get("description") or "",
                "sides": sides,
            }
        )
    return games


def is_final(game: dict) -> bool:
    status_name = game.get("status_name") or ""
    if status_name in FINAL_STATUSES:
        return True
    if status_name in INCOMPLETE_STATUSES:
        return False
    return bool(game.get("completed")) and status_name.startswith("STATUS_FINAL")


def find_espn_game(matchup: dict[str, float], espn_games: list[dict], used: set[int]) -> dict | None:
    wanted = set(matchup)
    for index, game in enumerate(espn_games):
        if index in used:
            continue
        if set(game["sides"]) == wanted:
            used.add(index)
            return game
    return None


def grade_matchup(matchup: dict[str, float], game: dict) -> tuple[str | None, str]:
    teams = list(matchup)
    team_a, team_b = teams[0], teams[1]
    score_a = game["sides"].get(team_a)
    score_b = game["sides"].get(team_b)
    status = game.get("status_name") or "UNKNOWN"

    if not is_final(game):
        return None, f"{status}: leaving blank until the game is final"

    if score_a is None or score_b is None:
        return None, f"{status}: missing score, leaving blank"

    adj_a = score_a + matchup[team_a]
    adj_b = score_b + matchup[team_b]
    a_covers = adj_a > score_b
    b_covers = adj_b > score_a

    if a_covers and not b_covers:
        winner = team_a
    elif b_covers and not a_covers:
        winner = team_b
    else:
        return None, (
            f"{status}: push/tie after the spread "
            f"({team_a} {score_a} {matchup[team_a]:+}, "
            f"{team_b} {score_b} {matchup[team_b]:+}); leaving blank"
        )

    detail = (
        f"{team_a} {score_a} ({matchup[team_a]:+}) vs "
        f"{team_b} {score_b} ({matchup[team_b]:+}) -> {winner}"
    )
    return winner, detail


def read_results_file() -> tuple[str, list[str], bool]:
    if not RESULTS_PATH.exists():
        return RESULTS_HEADER, [], True
    raw = RESULTS_PATH.read_bytes()
    newline = "\r\n" if b"\r\n" in raw else "\n"
    text = raw.decode("utf-8-sig")
    ended_with_newline = text.endswith("\n")
    lines = text.splitlines()
    if not lines:
        return RESULTS_HEADER, [], ended_with_newline
    return lines[0], lines[1:], ended_with_newline


def parse_results_rows(lines: list[str]) -> dict[int, list[str]]:
    rows: dict[int, list[str]] = {}
    for line in lines:
        if not line.strip():
            continue
        cells = next(csv.reader([line]))
        if not cells:
            continue
        week_text = clean_cell(cells[0])
        if not week_text.isdigit():
            continue
        winners = [clean_cell(cell) for cell in cells[1:GAME_COUNT + 1]]
        while len(winners) < GAME_COUNT:
            winners.append("")
        rows[int(week_text)] = winners
    return rows


def format_week_row(week: int, winners: list[str]) -> str:
    padded = list(winners[:GAME_COUNT])
    while len(padded) < GAME_COUNT:
        padded.append("")
    return ", ".join([str(week), *padded]).rstrip()


def winners_equivalent(left: str, right: str) -> bool:
    def normalize(name: str) -> str:
        team = clean_cell(name)
        team = INDEX_TEAM_NORMALIZATIONS.get(team, team)
        return team

    return normalize(left) == normalize(right)


def build_updated_results(
    original_header: str,
    original_lines: list[str],
    week: int,
    new_winners: list[str],
    ended_with_newline: bool,
) -> str:
    new_row = format_week_row(week, new_winners)
    replaced = False
    output_lines = [original_header or RESULTS_HEADER]
    insert_at = None

    for line in original_lines:
        cells = next(csv.reader([line])) if line.strip() else []
        week_text = clean_cell(cells[0]) if cells else ""
        if week_text.isdigit() and int(week_text) == week:
            output_lines.append(new_row)
            replaced = True
            continue
        if (
            not replaced
            and insert_at is None
            and week_text.isdigit()
            and int(week_text) > week
        ):
            insert_at = len(output_lines)
        output_lines.append(line)

    if not replaced:
        if insert_at is None:
            output_lines.append(new_row)
        else:
            output_lines.insert(insert_at, new_row)

    text = "\n".join(output_lines)
    if ended_with_newline or not RESULTS_PATH.exists():
        text += "\n"
    return text


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = load_config()
    week = args.week if args.week is not None else int(config["currentWeek"])
    year = season_start_year(config["seasonYear"])

    matchups = parse_week_matchups(week)
    espn_games = fetch_scoreboard(week, year)
    header, result_lines, ended_with_newline = read_results_file()
    existing_rows = parse_results_rows(result_lines)
    existing = existing_rows.get(week, [""] * GAME_COUNT)

    print(f"Season {year} regular season, week {week}")
    print(f"Loaded {len(matchups)} pool games from picks.csv")
    print(f"Fetched {len(espn_games)} ESPN events")
    print()

    used: set[int] = set()
    new_winners: list[str] = []
    graded_count = 0

    for index in range(max(GAME_COUNT, len(matchups))):
        game_no = index + 1
        previous = existing[index] if index < len(existing) else ""
        if index >= len(matchups):
            new_winners.append(previous)
            continue

        matchup = matchups[index]
        teams = list(matchup)
        label = (
            f"{teams[0]} {matchup[teams[0]]:+} vs {teams[1]} {matchup[teams[1]]:+}"
        )
        espn_game = find_espn_game(matchup, espn_games, used)

        if espn_game is None:
            winner = previous
            note = "no ESPN match found; keeping existing result" if previous else "no ESPN match found; leaving blank"
            print(f"Game {game_no}: {label}")
            print(f"  {note}")
            new_winners.append(winner)
            continue

        winner, detail = grade_matchup(matchup, espn_game)
        if winner:
            graded_count += 1
            new_winners.append(winner)
        else:
            # Incomplete or ungradable games stay blank so the site does not
            # treat an unfinished game as decided. Keep a prior value only when
            # ESPN has no usable final score and a winner was already recorded.
            if previous and is_final(espn_game):
                winner = previous
                detail += f"; keeping existing result {previous!r}"
            else:
                winner = ""
            new_winners.append(winner)

        csv_note = previous or "(blank)"
        if not previous and not winner:
            status = "still blank"
        elif clean_cell(winner) == clean_cell(previous):
            status = "match"
        elif winners_equivalent(winner, previous):
            status = "match after index.html team-name normalization"
        else:
            status = "DIFFERS from results.csv"
        print(f"Game {game_no}: {label}")
        print(f"  ESPN: {espn_game.get('name')} [{espn_game.get('status_name')}]")
        print(f"  {detail}")
        print(f"  results.csv: {csv_note} ({status})")

    unused = [
        game["name"]
        for idx, game in enumerate(espn_games)
        if idx not in used
    ]
    if unused:
        print()
        print("ESPN games not on this week's pick sheet:")
        for name in unused:
            print(f"  - {name}")

    print()
    print(f"Graded {graded_count} completed pool game(s)")
    proposed = format_week_row(week, new_winners)
    current_row = format_week_row(week, existing) if week in existing_rows else "(missing row)"
    print(f"Current row:  {current_row}")
    print(f"Proposed row: {proposed}")

    updated_text = build_updated_results(
        header, result_lines, week, new_winners, ended_with_newline
    )
    original_text = RESULTS_PATH.read_text(encoding="utf-8") if RESULTS_PATH.exists() else ""
    changed = updated_text != original_text

    if args.dry_run:
        print("Dry run: results.csv was not modified")
        print("File would change" if changed else "File already matches the proposed row")
        return 0

    if not changed:
        print("results.csv already up to date")
        return 0

    RESULTS_PATH.write_text(updated_text, encoding="utf-8", newline="\n")
    print(f"Wrote week {week} to {RESULTS_PATH.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
