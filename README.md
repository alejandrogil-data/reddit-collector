# Reddit Collector

Collects the top posts of a list of subreddits through the official Reddit API (PRAW) and
saves them into clean folders: one folder per subreddit, one folder per post, with
`post.json`, `comments.json` and an `images` folder, plus one `index.csv` at the top.
Stops politely when Reddit slows down, and continues where it left off if it is stopped.

Setup takes about 5 minutes. You only ever edit `config.txt`.

## 1. Create a Reddit app (one time, 2 minutes)

1. Log in to Reddit in your browser and open <https://www.reddit.com/prefs/apps>.
2. At the bottom, click **"are you a developer? create an app..."**.
3. Fill in:
   - **name**: `reddit-collector` (anything works)
   - type: choose **script**
   - **redirect uri**: `http://localhost:8080`
   - leave the rest empty, click **create app**.
4. Under the app name you will see a short code (the **client id**, about 14 characters)
   and a **secret**. Copy both.
5. Open `config.txt` and paste them into `client_id = ...` and `client_secret = ...`.

The tool only reads public data. It never posts, votes or sends anything.

## 2. Install Python (one time, if you don't have it)

Download it from <https://www.python.org/downloads/windows/> and, during installation,
tick **"Add python.exe to PATH"**. Any version from 3.9 up works.

## 3. Choose what to collect

Open `config.txt`:

```
subreddits = candles, Soapmaking, Etsy
time_range = month          # month | year | all
posts_per_subreddit = 250
comments_per_post = 50
output_folder = output
```

Change the subreddit list or the time range any time, no code involved.

## 4. Run it

Double-click **`run.bat`**. The first run installs what it needs (about a minute), then
starts collecting. A log of everything shows on screen and is saved in `output/run.log`.

To stop it, press **Ctrl+C** or close the window. Run `run.bat` again later and it
continues from the next post; nothing is downloaded twice.

## What you get

```
output/
  index.csv            one row per post: subreddit, title, score, comments, link, folder_path, ...
  progress.json        internal: which posts are already done (do not delete, it is what makes resume work)
  run.log
  candles/
    2026-12-03_1abc23_Best wax for strong scent throw/
      post.json        title, text, score, number of comments, date, link, post type, video link ...
      comments.json    top comments by score: text, score, reply_level (0 = top-level), date
      images/          image_01.jpg, gallery_01.jpg ... thumbnail.jpg
```

- Galleries: every image of the gallery is saved. Videos: the link only, in `post.json`.
- Deleted or removed posts and comments are skipped.
- To zip everything, right-click the `output` folder → Send to → Compressed folder.

## If something goes wrong

- *"client_id / client_secret are missing"*: step 1 is not done, or the values were not pasted into `config.txt`.
- *"received 401"* or *"received 403"*: the client id or secret is wrong, or the app type is not "script". Re-check step 1.
- *"Reddit asked us to slow down"*: normal. The tool waits and continues by itself.
- To collect a subreddit again from scratch (for example a new month), delete its folder inside
  `output` and remove its line from `progress.json`, or simply change `output_folder` in `config.txt`.
