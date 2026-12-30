"""Refresh gameweeks, injuries and match xG from the free Fantasy Premier League feed.
Writes data.json and embeds the same data in index.html. No key needed."""
from concurrent.futures import ThreadPoolExecutor
import json, re, gzip, datetime, urllib.request, pathlib
HERE = pathlib.Path(__file__).parent
FPL = "https://fantasy.premierleague.com/api/"
NAMES = {"Bournemouth": "AFC Bournemouth", "Brighton": "Brighton & Hove Albion", "Leeds": "Leeds United",
         "Man City": "Manchester City", "Man Utd": "Manchester United", "Newcastle": "Newcastle United",
         "Nott'm Forest": "Nottingham Forest", "Spurs": "Tottenham Hotspur"}

def get(path):
    req = urllib.request.Request(FPL + path, headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"})
    raw = urllib.request.urlopen(req, timeout=40).read()
    return json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)

boot, fixtures = get("bootstrap-static/"), get("fixtures/")
team = {t["id"]: NAMES.get(t["name"], t["name"]) for t in boot["teams"]}
weeks = {}
for f in fixtures:
    if f["event"] and f["kickoff_time"]:
        weeks.setdefault(f["event"], []).append([team[f["team_h"]], team[f["team_a"]], f["kickoff_time"]])
injuries = {}
for p in boot["elements"]:
    if p["status"] in "ids" and p["news"]:
        injuries.setdefault(team[p["team"]], []).append([p["web_name"], p["status"], p["news"]])
# Match xG: add up each player's expected goals. Finished matches are kept from the last run.
page_data = HERE / "data.json"
xg = json.loads(page_data.read_text(encoding="utf-8")).get("xg", {}) if page_data.exists() else {}
club = {p["id"]: p["team"] for p in boot["elements"]}
over = {f["id"]: f for f in fixtures if f["finished_provisional"] and f["event"]}
key = lambda f: team[f["team_h"]] + "|" + team[f["team_a"]]
recent = max([f["event"] for f in over.values()], default=0) - 1
for week in sorted({f["event"] for f in over.values() if key(f) not in xg or f["event"] >= recent}):
    totals, skip = {}, set()
    for el in get(f"event/{week}/live/")["elements"]:
        value, games = float(el["stats"]["expected_goals"]), [x["fixture"] for x in el["explain"]]
        for g in games:
            totals.setdefault(g, {})
        if not value:
            continue
        f = over.get(games[0]) if len(games) == 1 else None
        # Leave a match out when a player's share can't be placed (two games in a week, or a later transfer)
        if len(games) > 1 or (f and club[el["id"]] not in (f["team_h"], f["team_a"])):
            skip.update(games)
        elif f:
            totals[games[0]][club[el["id"]]] = totals[games[0]].get(club[el["id"]], 0) + value
    for g, t in totals.items():
        f = over.get(g)
        if f and g not in skip and sum(t.values()) > 0:
            xg[key(f)] = [round(t.get(f["team_h"], 0), 1), round(t.get(f["team_a"], 0), 1)]
# Hayters TV press conferences: Arteta and current Arsenal players. If YouTube changes or fails, keep the last list.
def hayters(squad, old):
    now = datetime.datetime.now(datetime.timezone.utc)
    found = {v["u"]: v for v in old}
    def page(url):
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en", "Cookie": "SOCS=CAI"})
        return urllib.request.urlopen(req, timeout=30).read().decode("utf-8")
    def videos(o):
        if isinstance(o, dict):
            if "videoRenderer" in o:
                yield o["videoRenderer"]
            for x in o.values():
                yield from videos(x)
        elif isinstance(o, list):
            for x in o:
                yield from videos(x)
    try:
        for q in ("arteta", "arsenal"):
            m = re.search(r"var ytInitialData = (\{.*?\});</script>", page("https://www.youtube.com/@HaytersTV/search?query=" + q), re.S)
            for v in videos(json.loads(m[1])):
                title = "".join(r["text"] for r in v["title"]["runs"])
                age = re.match(r"(?:Streamed )?(\d+) ?(m|h|d|minutes?|hours?|days?) ago", v.get("publishedTimeText", {}).get("simpleText", ""))
                length = [int(x) for x in v.get("lengthText", {}).get("simpleText", "0:0").split(":")]
                minutes = sum(x * 60 ** i for i, x in enumerate(reversed(length))) / 60
                parts = title.split(" | ")
                who = next((n for n in ["Arteta"] + squad for x in parts[1:] if n and re.search(rf"\b{re.escape(n)}\b", x) and " v " not in x and not re.search(r"\d-\d", x)), None)
                if not age or minutes < 1.5 or not who:
                    continue
                url = "https://www.youtube.com/watch?v=" + v["videoId"]
                when = now - datetime.timedelta(**{{"m": "minutes", "h": "hours", "d": "days"}[age[2][0]]: int(age[1])})
                match = next((x for x in parts[1:] if " v " in x or re.search(r"\d-\d", x)), "")
                found.setdefault(url, {"who": who, "t": parts[0], "m": match, "u": url, "s": f"Hayters TV, {round(minutes)} min", "d": when.strftime("%Y-%m-%dT%H:%M:%SZ")})
    except Exception as x:
        print("Hayters TV not updated:", x)
    oldest = (now - datetime.timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return sorted((v for v in found.values() if v["d"] > oldest), key=lambda v: v["d"], reverse=True)

# Players aged 19 or under in the five big leagues, so the app can spot teenage scorers. Refreshed once a day.
BIG5 = ("eng.1", "esp.1", "ita.1", "ger.1", "fra.1")

def espn(path):
    req = urllib.request.Request("https://site.api.espn.com/apis/site/v2/sports/soccer/" + path, headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"})
    raw = urllib.request.urlopen(req, timeout=30).read()
    return json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)

# What teenagers did in each finished game of the last 30 days: goals, assists, saves, clean sheets, starts.
# Each game is read once, then kept.
def teen_games(born, old):
    now, out = datetime.datetime.now(datetime.timezone.utc), {}
    since = (now - datetime.timedelta(days=30)).strftime("%Y-%m-%d")
    months = sorted({since[:7].replace("-", ""), now.strftime("%Y%m")})
    def one(job):
        lg, e = job
        rows = []
        for t in espn(f"{lg}/summary?event={e['id']}").get("rosters", []):
            for p in t.get("roster", []):
                b = born.get(p["athlete"]["id"])
                st = {x["name"]: int(x.get("value") or 0) for x in p.get("stats", [])}
                if not b or not (p.get("starter") or st.get("subIns")):
                    continue
                d = e["date"][:10]
                rows.append({"n": p["athlete"]["displayName"], "age": int(d[:4]) - int(b[:4]) - (d[5:] < b[5:]),
                    "g": st.get("totalGoals", 0), "a": st.get("goalAssists", 0), "sv": st.get("saves", 0), "ga": st.get("goalsConceded", 0),
                    "st": int(bool(p.get("starter"))), "off": int(bool(p.get("subbedOut"))), "pos": (p.get("position") or {}).get("abbreviation", "")})
        return e["id"], rows
    jobs = []
    for lg in BIG5:
        for m in months:
            for e in espn(f"{lg}/scoreboard?dates={m}").get("events", []):
                if e["status"]["type"].get("completed") and e["date"][:10] >= since:
                    if e["id"] in old: out[e["id"]] = old[e["id"]]
                    else: jobs.append((lg, e))
    with ThreadPoolExecutor(6) as pool:
        out.update(pool.map(one, jobs))
    return out

def kids(old):
    old = squads(old)
    try:
        return {**old, "games": teen_games(old.get("born", {}), old.get("games", {}))}
    except Exception as x:
        print("Teenage performances not updated:", x)
        return old

def squads(old):
    today = datetime.date.today().isoformat()
    if old.get("day") == today:
        return old
    try:
        born, cut = {}, f"{datetime.date.today().year - 20}{today[4:]}"
        for lg in BIG5:
            ids = [t["team"]["id"] for t in espn(lg + "/teams")["sports"][0]["leagues"][0]["teams"]]
            with ThreadPoolExecutor(6) as pool:
                for squad_list in pool.map(lambda i: espn(f"{lg}/teams/{i}/roster"), ids):
                    for a in squad_list.get("athletes", []):
                        if (a.get("dateOfBirth") or "")[:10] > cut:
                            born[a["id"]] = a["dateOfBirth"][:10]
        return {**old, "day": today, "born": born}
    except Exception as x:
        print("Teenagers not updated:", x)
        return old

# Fantasy: kindest and toughest runs over the next five gameweeks, plus one player to buy.
def fantasy():
    ahead = next((e for e in boot["events"] if e["is_next"]), None)
    if not ahead:
        return None
    table = {t["id"]: t for t in boot["teams"]}
    points = {i: 0 for i in table}
    for f in fixtures:
        if f["finished_provisional"] and f["event"]:
            h, a = f["team_h_score"], f["team_a_score"]
            points[f["team_h"]] += 3 if h > a else h == a
            points[f["team_a"]] += 3 if a > h else h == a
    runs = []
    for t in table:
        run = [(f, f["team_h"] == t) for f in sorted(fixtures, key=lambda f: f["kickoff_time"] or "") if f["event"] and ahead["id"] <= f["event"] < ahead["id"] + 5 and t in (f["team_h"], f["team_a"])]
        games = [[table[f["team_a" if home else "team_h"]]["short_name"], "H" if home else "A", f["team_h_difficulty" if home else "team_a_difficulty"]] for f, home in run]
        # A double gameweek adds ease and a blank removes it. Ties are split by how many points the opponents have.
        ease = sum(6 - g[2] for g in games)
        rivals = sum(points[f["team_a" if home else "team_h"]] for f, home in run)
        runs.append((ease, -rivals, t, games))
    runs.sort(reverse=True)
    ease = {t: e / 5 for e, _, t, _ in runs}
    def score(p):
        return float(p["form"]) * (1 + 0.35 * (ease[p["team"]] - 2.8)) + 2 * float(p["expected_goal_involvements_per_90"])
    # Someone you probably don't own: fit, a regular starter, outfield, in under a quarter of teams.
    fit = [p for p in boot["elements"] if p["status"] == "a" and p["chance_of_playing_next_round"] in (None, 100) and p["element_type"] in (2, 3, 4)
           and p["minutes"] >= 55 * ahead["id"] * 0.7 and float(p["selected_by_percent"]) < 25]
    picks, clubs = [], {}
    for p in sorted(fit, key=score, reverse=True):
        clubs[p["team"]] = clubs.get(p["team"], 0) + 1
        if clubs[p["team"]] <= 2 and len(picks) < 8:
            picks.append(p)
    row = lambda r: [team[r[2]], r[3]]
    return {"week": ahead["id"], "deadline": ahead["deadline_time"], "easy": [row(r) for r in runs[:3]], "hard": [row(r) for r in runs[::-1][:3]],
            "picks": [{"n": best["web_name"], "full": best["first_name"] + " " + best["second_name"], "club": team[best["team"]], "pos": {2: "defender", 3: "midfielder", 4: "forward"}[best["element_type"]],
                              "cost": best["now_cost"] / 10, "own": best["selected_by_percent"], "form": best["form"], "goals": best["goals_scored"], "assists": best["assists"],
                              "next": next(r[3][:3] for r in runs if r[2] == best["team"])} for best in picks]}

notes = json.loads((HERE / "notes.json").read_text(encoding="utf-8"))
squad = sorted({p["second_name"].split()[-1] for p in boot["elements"] if team[p["team"]] == "Arsenal" and p["status"] != "u"} | {p["web_name"].split(".")[-1] for p in boot["elements"] if team[p["team"]] == "Arsenal" and p["status"] != "u"})
last = json.loads(page_data.read_text(encoding="utf-8")) if page_data.exists() else {}
data = {"updated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "weeks": weeks, "injuries": injuries, "xg": xg,
        "notes": notes["notes"], "voices": notes.get("voices", []),
        "squad": squad, "fantasy": fantasy(), "kids": kids(last.get("kids", {})), "hayters": hayters(squad, last.get("hayters", []))}
text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
(HERE / "data.json").write_text(text, encoding="utf-8")
page = HERE / "index.html"
safe = text.replace("<", "\\u003c")
html = page.read_text(encoding="utf-8")
html, n = re.subn(r'(<script type="application/json" id="seed">).*?(</script>)', lambda m: m[1] + safe + m[2], html, flags=re.S)
assert n == 1
page.write_text(html, encoding="utf-8")
print(len(weeks), "gameweeks,", sum(map(len, injuries.values())), "injury flags,", len(xg), "matches with xG,", len(data["hayters"]), "Hayters TV videos")
