# Premier Digest

Google and their sports live scores and previews have let us down. It is now time to build our own way to easily and effectively view livescores without difficult UI hassles. Welcome to Premier Digest, an easy way to view Arsenal and Premier league Scores (that dont revert you back to Gameweek 2 on going back).

## How it works

- `index.html` is the whole app. It reads scores straight from ESPN's public feed.
- `update_data.py` refreshes injuries, xG, fantasy picks, teenage performances and Hayters TV links into `data.json`. The workflow is set to run it every 30 minutes.
- `notes.json` holds the match stories.
