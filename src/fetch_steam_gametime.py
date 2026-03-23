#!/usr/bin/env python3
"""Fetch Steam playtime data and generate a self-contained HTML report grouped by genre."""

import argparse
import html
import json
import logging
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

SCRIPT_DIR = Path(__file__).parent
GENRE_CACHE_PATH = SCRIPT_DIR / "genre_cache.json"
ACHIEVEMENT_CACHE_PATH = SCRIPT_DIR / "achievement_cache.json"
OUTPUT_PATH = SCRIPT_DIR / "steam_report.html"
STORE_API_DELAY = 0.5
ACHIEVEMENT_API_DELAY = 0.2


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def create_session():
    session = requests.Session()
    retry = Retry(total=3, backoff_factor=1, status_forcelist=[429, 500, 502, 503, 504])
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


# ---------------------------------------------------------------------------
# Steam owned-games API
# ---------------------------------------------------------------------------

def fetch_owned_games(session, steam_id, api_key):
    url = (
        "https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/"
        f"?key={api_key}&steamid={steam_id}"
        "&include_appinfo=true&include_played_free_games=true&format=json"
    )
    resp = session.get(url, timeout=30)
    resp.raise_for_status()
    data = resp.json()

    if "response" not in data or "games" not in data["response"]:
        logger.error("No games returned. Profile may be private or Steam ID invalid.")
        sys.exit(1)

    seen = set()
    games = []
    for g in data["response"]["games"]:
        hours = round(g["playtime_forever"] / 60, 1)
        if hours <= 0:
            continue
        seen.add(g["appid"])
        games.append({
            "appid": g["appid"],
            "name": g["name"],
            "playtime_hours": hours,
        })

    logger.info(f"Fetched {len(games)} games from GetOwnedGames")

    # Some free-to-play games (e.g. Dota 2) are missing from GetOwnedGames.
    # Supplement with GetRecentlyPlayedGames to catch them.
    recent = fetch_recently_played(session, steam_id, api_key)
    added = 0
    for g in recent:
        if g["appid"] not in seen:
            hours = round(g["playtime_forever"] / 60, 1)
            if hours <= 0:
                continue
            seen.add(g["appid"])
            games.append({
                "appid": g["appid"],
                "name": g["name"],
                "playtime_hours": hours,
            })
            added += 1
    if added:
        logger.info(f"Added {added} extra games from RecentlyPlayed")

    logger.info(f"Total: {len(games)} games with playtime > 0")
    return games


def fetch_recently_played(session, steam_id, api_key):
    url = (
        "https://api.steampowered.com/IPlayerService/GetRecentlyPlayedGames/v1/"
        f"?key={api_key}&steamid={steam_id}&count=0&format=json"
    )
    try:
        resp = session.get(url, timeout=30)
        resp.raise_for_status()
        return resp.json().get("response", {}).get("games", [])
    except Exception as e:
        logger.warning(f"GetRecentlyPlayedGames failed: {e}")
        return []


# ---------------------------------------------------------------------------
# Genre cache + Steam Store API
# ---------------------------------------------------------------------------

def load_genre_cache():
    if GENRE_CACHE_PATH.exists():
        with open(GENRE_CACHE_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_genre_cache(cache):
    with open(GENRE_CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=2, ensure_ascii=False)


def fetch_genres(session, games, cache):
    to_fetch = [g for g in games if str(g["appid"]) not in cache]
    if not to_fetch:
        logger.info("All genres cached")
        return cache

    logger.info(f"Fetching genres for {len(to_fetch)} games ...")
    delay = STORE_API_DELAY
    for i, game in enumerate(to_fetch):
        appid = str(game["appid"])
        try:
            resp = session.get(
                f"https://store.steampowered.com/api/appdetails?appids={appid}&l=english",
                timeout=15,
            )
            if resp.status_code == 429:
                logger.warning(f"Rate limited, pausing 10s ...")
                time.sleep(10)
                delay = min(delay + 0.3, 2.0)
                resp = session.get(
                    f"https://store.steampowered.com/api/appdetails?appids={appid}&l=english",
                    timeout=15,
                )
            if resp.status_code == 200:
                info = resp.json().get(appid, {})
                if info.get("success"):
                    genres = [g["description"] for g in info["data"].get("genres", [])]
                    cache[appid] = genres if genres else ["Unknown"]
                else:
                    cache[appid] = ["Unknown"]
            else:
                cache[appid] = ["Unknown"]
        except Exception as e:
            logger.warning(f"Genre fetch failed for {game['name']}: {e}")
            cache[appid] = ["Unknown"]

        if (i + 1) % 20 == 0:
            logger.info(f"  {i + 1}/{len(to_fetch)}")
            save_genre_cache(cache)

        time.sleep(delay)

    save_genre_cache(cache)
    logger.info("Genre fetch complete")
    return cache


# ---------------------------------------------------------------------------
# Achievement cache + Steam User Stats API
# ---------------------------------------------------------------------------

def load_achievement_cache():
    if ACHIEVEMENT_CACHE_PATH.exists():
        with open(ACHIEVEMENT_CACHE_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_achievement_cache(cache):
    with open(ACHIEVEMENT_CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=2, ensure_ascii=False)


def fetch_achievements(session, games, steam_id, api_key, cache):
    to_fetch = [g for g in games if str(g["appid"]) not in cache]
    if not to_fetch:
        logger.info("All achievements cached")
        return cache

    logger.info(f"Fetching achievements for {len(to_fetch)} games ...")
    for i, game in enumerate(to_fetch):
        appid = str(game["appid"])
        try:
            resp = session.get(
                "https://api.steampowered.com/ISteamUserStats/GetPlayerAchievements/v1/"
                f"?key={api_key}&steamid={steam_id}&appid={appid}&format=json",
                timeout=15,
            )
            if resp.status_code == 200:
                pstats = resp.json().get("playerstats", {})
                achievements = pstats.get("achievements", [])
                if achievements:
                    achieved = sum(1 for a in achievements if a.get("achieved"))
                    cache[appid] = {"achieved": achieved, "total": len(achievements)}
                else:
                    cache[appid] = None
            else:
                cache[appid] = None
        except Exception:
            cache[appid] = None

        if (i + 1) % 20 == 0:
            logger.info(f"  {i + 1}/{len(to_fetch)}")
            save_achievement_cache(cache)

        time.sleep(ACHIEVEMENT_API_DELAY)

    save_achievement_cache(cache)
    logger.info("Achievement fetch complete")
    return cache


# ---------------------------------------------------------------------------
# Report data
# ---------------------------------------------------------------------------

def build_report(games, genre_cache, achievement_cache):
    for game in games:
        genres = genre_cache.get(str(game["appid"]), ["Unknown"])
        game["genre"] = next((g for g in genres if g != "Free to Play"), genres[0])
        game["all_genres"] = genres
        ach = achievement_cache.get(str(game["appid"]))
        if ach:
            game["ach_achieved"] = ach["achieved"]
            game["ach_total"] = ach["total"]
            game["ach_pct"] = round(ach["achieved"] / ach["total"] * 100) if ach["total"] > 0 else 0
        else:
            game["ach_achieved"] = None
            game["ach_total"] = None
            game["ach_pct"] = None

    groups = {}
    for game in games:
        groups.setdefault(game["genre"], []).append(game)

    for g_list in groups.values():
        g_list.sort(key=lambda g: g["playtime_hours"], reverse=True)

    genre_stats = []
    for genre, genre_games in groups.items():
        total = round(sum(g["playtime_hours"] for g in genre_games), 1)
        genre_stats.append({"genre": genre, "total_hours": total, "count": len(genre_games), "games": genre_games})
    genre_stats.sort(key=lambda x: x["total_hours"], reverse=True)

    return {
        "total_hours": round(sum(g["playtime_hours"] for g in games), 1),
        "total_games": len(games),
        "genres": genre_stats,
    }


# ---------------------------------------------------------------------------
# HTML generation
# ---------------------------------------------------------------------------

HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Steam Playtime Report</title>
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:'Segoe UI',Tahoma,Geneva,Verdana,sans-serif;background:#1b2838;color:#c6d4df;padding:24px}
.wrap{max-width:1100px;margin:0 auto}
h1{color:#66c0f4;font-size:26px;margin-bottom:6px}
.subtitle{color:#8f98a0;font-size:14px;margin-bottom:24px}

/* summary */
.summary{display:flex;gap:16px;flex-wrap:wrap;margin-bottom:28px}
.stat{background:#2a475e;border-radius:6px;padding:16px 22px;flex:1;min-width:160px}
.stat-val{font-size:28px;font-weight:700;color:#66c0f4}
.stat-label{font-size:13px;color:#8f98a0;margin-top:4px}

/* genre bar */
.genre-bars{margin-bottom:32px}
.genre-bars h2{color:#66c0f4;font-size:18px;margin-bottom:14px}
.bar-row{display:flex;align-items:center;margin-bottom:8px}
.bar-label{width:160px;font-size:13px;text-align:right;padding-right:12px;color:#c6d4df;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.bar-track{flex:1;height:22px;background:#1b2838;border-radius:3px;overflow:hidden;position:relative}
.bar-fill{height:100%;background:#66c0f4;border-radius:3px;transition:width .3s}
.bar-val{position:absolute;right:8px;top:2px;font-size:12px;color:#1b2838;font-weight:600}

/* controls */
.controls{display:flex;gap:10px;align-items:center;margin-bottom:20px;flex-wrap:wrap}
.controls select,.controls input{background:#2a475e;color:#c6d4df;border:1px solid #3d6b8e;border-radius:4px;padding:7px 12px;font-size:14px}
.controls input{flex:1;min-width:200px;max-width:360px}

/* genre group */
.genre-group{margin-bottom:28px}
.genre-header{display:flex;justify-content:space-between;align-items:baseline;border-bottom:1px solid #2a475e;padding-bottom:6px;margin-bottom:10px}
.genre-header h3{color:#66c0f4;font-size:16px}
.genre-header span{color:#8f98a0;font-size:13px}

/* game row */
.game{display:flex;align-items:center;gap:14px;padding:8px 12px;border-radius:4px;transition:background .15s}
.game:hover{background:#2a475e}
.game-rank{color:#4c6b8a;font-size:13px;min-width:32px;text-align:right}
.game-img{width:120px;height:45px;object-fit:cover;border-radius:3px;background:#2a475e}
.game-name{flex:1;font-size:15px}
.game-name a{color:#c6d4df;text-decoration:none}
.game-name a:hover{color:#66c0f4}
.game-hours{color:#66c0f4;font-size:14px;font-weight:600;min-width:80px;text-align:right;white-space:nowrap}
.game-genres{color:#8f98a0;font-size:11px;margin-top:2px}
.game-stats{display:flex;flex-direction:column;align-items:flex-end;gap:4px;min-width:110px}
.ach{font-size:12px;color:#8f98a0;display:flex;align-items:center;gap:6px;white-space:nowrap}
.ach-bar{width:60px;height:6px;background:#1b2838;border-radius:3px;overflow:hidden}
.ach-fill{height:100%;border-radius:3px}
.ach-100{background:#4caf50}
.ach-high{background:#66c0f4}
.ach-mid{background:#c69026}
.ach-low{background:#8f98a0}

@media(max-width:640px){
  .bar-label{width:100px;font-size:12px}
  .game-img{width:80px;height:30px}
  .stat{min-width:120px;padding:12px 14px}
  .stat-val{font-size:22px}
}
</style>
</head>
<body>
<div class="wrap">
  <h1>Steam Playtime Report</h1>
  <p class="subtitle">Generated on %%GENERATED_DATE%%</p>
  <div id="app"></div>
</div>
<script>
const DATA = %%JSON_DATA%%;

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  if (attrs) Object.entries(attrs).forEach(([k,v]) => {
    if (k === 'className') el.className = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2).toLowerCase(), v);
    else el.setAttribute(k, v);
  });
  children.flat().forEach(c => {
    if (typeof c === 'string' || typeof c === 'number') el.appendChild(document.createTextNode(c));
    else if (c) el.appendChild(c);
  });
  return el;
}

function imgUrl(appid) {
  return `https://cdn.cloudflare.steamstatic.com/steam/apps/${appid}/header.jpg`;
}

function storeUrl(appid) {
  return `https://store.steampowered.com/app/${appid}`;
}

function render(filter, groupBy) {
  const app = document.getElementById('app');
  app.innerHTML = '';

  const lf = filter.toLowerCase();
  const filtered = DATA.genres.map(g => ({
    ...g,
    games: g.games.filter(gm => gm.name.toLowerCase().includes(lf))
  })).filter(g => g.games.length > 0);

  const totalHours = filtered.reduce((s, g) => s + g.games.reduce((s2, gm) => s2 + gm.playtime_hours, 0), 0);
  const totalGames = filtered.reduce((s, g) => s + g.games.length, 0);

  // summary
  const topGenre = filtered.length > 0 ? filtered[0].genre : '-';
  const summary = h('div', {className:'summary'},
    h('div', {className:'stat'}, h('div', {className:'stat-val'}, totalGames.toString()), h('div', {className:'stat-label'}, 'Games Played')),
    h('div', {className:'stat'}, h('div', {className:'stat-val'}, totalHours.toFixed(1)), h('div', {className:'stat-label'}, 'Total Hours')),
    h('div', {className:'stat'}, h('div', {className:'stat-val'}, topGenre), h('div', {className:'stat-label'}, 'Top Genre')),
  );
  app.appendChild(summary);

  // genre bars
  const maxHours = filtered.length > 0 ? filtered[0].total_hours : 1;
  const barsSection = h('div', {className:'genre-bars'}, h('h2', null, 'Hours by Genre'));
  filtered.forEach(g => {
    const pct = Math.max((g.games.reduce((s, gm) => s + gm.playtime_hours, 0) / maxHours) * 100, 2);
    const hrs = g.games.reduce((s, gm) => s + gm.playtime_hours, 0).toFixed(1);
    barsSection.appendChild(h('div', {className:'bar-row'},
      h('div', {className:'bar-label'}, g.genre),
      h('div', {className:'bar-track'},
        h('div', {className:'bar-fill', style:`width:${pct}%`}),
        h('div', {className:'bar-val'}, `${hrs}h`),
      ),
    ));
  });
  app.appendChild(barsSection);

  // controls
  const controls = h('div', {className:'controls'},
    h('select', {id:'groupSel', onChange: () => render(document.getElementById('filterInput').value, document.getElementById('groupSel').value)},
      h('option', {value:'genre'}, 'Group by Genre'),
      h('option', {value:'flat'}, 'Flat List'),
    ),
    h('input', {id:'filterInput', type:'text', placeholder:'Filter games ...', value:filter, onInput: (e) => render(e.target.value, document.getElementById('groupSel').value)}),
  );
  app.appendChild(controls);

  // restore select states
  setTimeout(() => {
    document.getElementById('groupSel').value = groupBy;
  });

  // game list
  let rank = 0;
  const sortFn = (a, b) => b.playtime_hours - a.playtime_hours;

  if (groupBy === 'flat') {
    const all = filtered.flatMap(g => g.games).sort(sortFn);
    const group = h('div', {className:'genre-group'});
    all.forEach(gm => {
      rank++;
      group.appendChild(gameRow(gm, rank));
    });
    app.appendChild(group);
  } else {
    filtered.forEach(g => {
      const sorted = [...g.games].sort(sortFn);
      const totalH = sorted.reduce((s, gm) => s + gm.playtime_hours, 0).toFixed(1);
      const section = h('div', {className:'genre-group'},
        h('div', {className:'genre-header'},
          h('h3', null, g.genre),
          h('span', null, `${sorted.length} games, ${totalH} hours`),
        ),
      );
      sorted.forEach(gm => {
        rank++;
        section.appendChild(gameRow(gm, rank));
      });
      app.appendChild(section);
    });
  }
}

function achColorClass(pct) {
  if (pct === 100) return 'ach-100';
  if (pct >= 60) return 'ach-high';
  if (pct >= 30) return 'ach-mid';
  return 'ach-low';
}

function gameRow(gm, rank) {
  const img = h('img', {className:'game-img', src:imgUrl(gm.appid), alt:gm.name, loading:'lazy'});
  img.onerror = function(){ this.style.display='none'; };
  const nameLink = h('a', {href:storeUrl(gm.appid), target:'_blank'}, gm.name);
  const stats = h('div', {className:'game-stats'},
    h('span', {className:'game-hours'}, `${gm.playtime_hours} h`),
  );
  if (gm.ach_total != null && gm.ach_total > 0) {
    const pct = gm.ach_pct;
    const fill = h('div', {className:`ach-fill ${achColorClass(pct)}`, style:`width:${pct}%`});
    stats.appendChild(h('div', {className:'ach'},
      h('div', {className:'ach-bar'}, fill),
      `${pct}% (${gm.ach_achieved}/${gm.ach_total})`,
    ));
  }
  return h('div', {className:'game'},
    h('span', {className:'game-rank'}, rank.toString()),
    img,
    h('div', {className:'game-name'}, nameLink, h('div', {className:'game-genres'}, (gm.all_genres||[]).join(', '))),
    stats,
  );
}

render('', 'genre');
</script>
</body>
</html>"""


def generate_html(report_data):
    from datetime import datetime
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    data_json = json.dumps(report_data, ensure_ascii=False)
    content = HTML_TEMPLATE.replace("%%JSON_DATA%%", data_json).replace("%%GENERATED_DATE%%", now)
    OUTPUT_PATH.write_text(content, encoding="utf-8")
    logger.info(f"Report saved to {OUTPUT_PATH}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Fetch Steam playtime and generate an HTML report.")
    parser.add_argument("steam_id", help="Steam64 ID (17 digits)")
    parser.add_argument("api_key", help="Steam Web API Key")
    parser.add_argument("--skip-genres", action="store_true", help="Skip genre fetching (faster, no grouping)")
    parser.add_argument("--skip-achievements", action="store_true", help="Skip achievement fetching")
    args = parser.parse_args()

    if not args.steam_id.isdigit() or len(args.steam_id) != 17:
        logger.error("Invalid Steam64 ID. Must be 17 digits.")
        sys.exit(1)

    session = create_session()
    games = fetch_owned_games(session, args.steam_id, args.api_key)

    if args.skip_genres:
        genre_cache = {str(g["appid"]): ["Unknown"] for g in games}
    else:
        genre_cache = load_genre_cache()
        genre_cache = fetch_genres(session, games, genre_cache)

    if args.skip_achievements:
        achievement_cache = {}
    else:
        achievement_cache = load_achievement_cache()
        achievement_cache = fetch_achievements(session, games, args.steam_id, args.api_key, achievement_cache)

    report = build_report(games, genre_cache, achievement_cache)
    generate_html(report)

    # also dump raw JSON
    json_path = SCRIPT_DIR / "steam_playtime.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    logger.info(f"JSON data saved to {json_path}")

    print(f"\nDone! Opening {OUTPUT_PATH} ...")
    open_file(OUTPUT_PATH)


def open_file(path):
    p = str(path)
    if platform.system() == "Windows":
        os.startfile(p)
    elif platform.system() == "Darwin":
        subprocess.run(["open", p])
    else:
        subprocess.run(["xdg-open", p])


if __name__ == "__main__":
    main()
