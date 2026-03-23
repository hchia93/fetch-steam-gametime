# Fetch Steam GameTime
![Steam API](https://img.shields.io/badge/Steam_API-Supported-2a475e?style=flat-square&logo=steam&logoColor=white)

A CLI tool that fetches your Steam playtime data and generates a self-contained HTML report, grouped by genre with achievement tracking.

![report](report.png)

## Features
- Playtime for all owned games, including free-to-play titles (e.g. Dota 2)
- Genre grouping via Steam Store API (cached locally)
- Achievement completion percentage per game
- Summary stats: total games, total hours, top genre
- Genre breakdown bar chart
- Search filter and group/flat view toggle
- Fully self-contained HTML output, no server required

## Prerequisites
- Python 3.10+
- Install dependencies:
  ```
  pip install -r src/requirements.txt
  ```
- A [Steam Web API Key](https://steamcommunity.com/dev/apikey)
- Your Steam64 ID (17-digit number from your profile URL)

## Usage

### Option A: Double-click
Run `src/run.bat`, enter your API key and Steam64 ID when prompted. The report opens automatically.

### Option B: Command line
```
python src/fetch_steam_gametime.py <steam64_id> <api_key>
```

Flags:
- `--skip-genres` — skip genre lookup (faster, no grouping)
- `--skip-achievements` — skip achievement lookup

### First run
Genre and achievement data are fetched from Steam's Store API and cached locally (`genre_cache.json`, `achievement_cache.json`). First run takes a few minutes for ~200+ games. Subsequent runs are near-instant.

## Output
- `src/steam_report.html` — open in any browser
- `src/steam_playtime.json` — raw data for programmatic use

## Notes
- Achievement data requires your Steam profile's **Game Details** to be set to **Public** (Steam > Profile > Edit Profile > Privacy Settings).
- Some free-to-play games are missing from Steam's `GetOwnedGames` API. The tool supplements with `GetRecentlyPlayedGames` to catch them.
