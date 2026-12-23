#!/usr/bin/env python3
"""
Reddit Collector
----------------
Collects the top posts of a list of subreddits through the official Reddit API
(PRAW) and saves everything into clean folders that an AI agent can read later.

Output layout (inside the output folder from config.txt):

    output/
      index.csv                          one row per post
      progress.json                      what is already done (used to resume)
      run.log                            log of every run
      <subreddit>/
        <YYYY-MM-DD>_<post_id>_<title>/
          post.json                      title, text, score, comments, date, link ...
          comments.json                  top comments with reply level
          images/                        images and thumbnails of the post

Everything is configured in config.txt (no code changes needed).
"""

import csv
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

try:
    import praw
    import prawcore
except ImportError:  # pragma: no cover
    print("PRAW is not installed. Run:  pip install -r requirements.txt")
    sys.exit(1)


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

DEFAULTS = {
    "client_id": "",
    "client_secret": "",
    "user_agent": "windows:reddit-collector:v1.0 (market research tool)",
    "subreddits": "",
    "time_range": "month",          # month | year | all  (also: day, week)
    "posts_per_subreddit": "250",
    "comments_per_post": "50",
    "output_folder": "output",
    "delay_seconds": "2",           # pause between posts
    "image_delay_seconds": "0.5",   # pause between image downloads
    "max_retries": "5",
    "download_images": "yes",
    "download_thumbnails": "yes",
}

VALID_TIME_RANGES = {"hour", "day", "week", "month", "year", "all"}
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".gif", ".webp")
DELETED_MARKERS = {"[removed]", "[deleted]"}


def read_config(path="config.txt"):
    """Read KEY = VALUE lines from config.txt. Lines starting with # are comments."""
    cfg = dict(DEFAULTS)
    p = Path(path)
    if not p.exists():
        raise SystemExit(f"config.txt not found next to the script ({p.resolve()}).")
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        cfg[key.strip().lower()] = value.strip()

    subs = [s.strip().lstrip("r/").strip("/") for s in re.split(r"[,\n;]", cfg["subreddits"]) if s.strip()]
    if not subs:
        raise SystemExit("No subreddits found in config.txt (key: subreddits).")
    if not cfg["client_id"] or not cfg["client_secret"]:
        raise SystemExit("client_id / client_secret are missing in config.txt. See README.md, step 1.")
    if cfg["time_range"] not in VALID_TIME_RANGES:
        raise SystemExit(f"time_range must be one of {sorted(VALID_TIME_RANGES)} (got '{cfg['time_range']}').")

    cfg["subreddits"] = subs
    cfg["posts_per_subreddit"] = int(cfg["posts_per_subreddit"])
    cfg["comments_per_post"] = int(cfg["comments_per_post"])
    cfg["delay_seconds"] = float(cfg["delay_seconds"])
    cfg["image_delay_seconds"] = float(cfg["image_delay_seconds"])
    cfg["max_retries"] = int(cfg["max_retries"])
    cfg["download_images"] = cfg["download_images"].lower() in ("yes", "true", "1")
    cfg["download_thumbnails"] = cfg["download_thumbnails"].lower() in ("yes", "true", "1")
    return cfg


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def setup_logging(output_folder):
    output_folder.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)s  %(message)s",
        handlers=[
            logging.FileHandler(output_folder / "run.log", encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )


def safe_name(text, max_len=60):
    """Make a string safe to use as a Windows folder name."""
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", text)
    text = re.sub(r"\s+", " ", text).strip().strip(". ")
    text = text[:max_len].strip().strip(". ")
    return text or "untitled"


def utc_date(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc)


def with_retries(func, what, max_retries, logger):
    """Run func(); on Reddit/network errors wait with exponential backoff and retry."""
    attempt = 0
    while True:
        try:
            return func()
        except prawcore.exceptions.TooManyRequests as e:
            wait = getattr(e, "retry_after", None) or 60
            attempt += 1
            if attempt > max_retries:
                raise
            logger.warning(f"Reddit asked us to slow down ({what}). Waiting {wait:.0f}s (try {attempt}/{max_retries}).")
            time.sleep(float(wait) + 1)
        except (prawcore.exceptions.ServerError,
                prawcore.exceptions.RequestException,
                requests.exceptions.RequestException) as e:
            attempt += 1
            if attempt > max_retries:
                raise
            wait = min(300, 5 * (2 ** (attempt - 1)))  # 5, 10, 20, 40, 80 ... max 300 s
            logger.warning(f"Temporary error ({what}): {type(e).__name__}. Retrying in {wait}s (try {attempt}/{max_retries}).")
            time.sleep(wait)


# --------------------------------------------------------------------------- #
# Progress (resume after stopping)
# --------------------------------------------------------------------------- #

class Progress:
    def __init__(self, path):
        self.path = path
        self.data = {"done": {}}  # {"done": {"<sub>|<time_range>": ["post_id", ...]}}
        if path.exists():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                pass
        self.data.setdefault("done", {})

    def key(self, sub, time_range):
        return f"{sub.lower()}|{time_range}"

    def is_done(self, sub, time_range, post_id):
        return post_id in self.data["done"].get(self.key(sub, time_range), [])

    def mark(self, sub, time_range, post_id):
        self.data["done"].setdefault(self.key(sub, time_range), []).append(post_id)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        tmp.replace(self.path)  # atomic on Windows and Linux


# --------------------------------------------------------------------------- #
# Index.csv
# --------------------------------------------------------------------------- #

INDEX_COLUMNS = ["subreddit", "title", "score", "comments", "link", "folder_path",
                 "post_id", "date_utc", "post_type", "images_saved"]


def append_index_row(index_path, row):
    new_file = not index_path.exists()
    with index_path.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=INDEX_COLUMNS)
        if new_file:
            writer.writeheader()
        writer.writerow(row)


# --------------------------------------------------------------------------- #
# Post, comments and images
# --------------------------------------------------------------------------- #

def is_removed_submission(s):
    if getattr(s, "author", None) is None:
        return True
    if getattr(s, "removed_by_category", None):
        return True
    if getattr(s, "is_self", False) and (getattr(s, "selftext", "") or "").strip() in DELETED_MARKERS:
        return True
    return False


def classify(s):
    if getattr(s, "is_gallery", False):
        return "gallery"
    if getattr(s, "is_video", False):
        return "video"
    url = (getattr(s, "url", "") or "").lower()
    if url.split("?")[0].endswith(IMAGE_EXTENSIONS) or "i.redd.it" in url:
        return "image"
    if getattr(s, "is_self", False):
        return "text"
    return "link"


def video_link(s):
    try:
        media = getattr(s, "media", None) or {}
        rv = media.get("reddit_video") or {}
        return rv.get("fallback_url") or s.url
    except Exception:
        return getattr(s, "url", "")


def image_urls(s):
    """Return a list of (name, url) image candidates for a submission (galleries: all items)."""
    out = []
    kind = classify(s)
    if kind == "gallery":
        items = ((getattr(s, "gallery_data", None) or {}).get("items") or [])
        meta = getattr(s, "media_metadata", None) or {}
        for i, item in enumerate(items, start=1):
            m = meta.get(item.get("media_id"), {}) or {}
            if m.get("status") not in (None, "valid"):
                continue
            src = (m.get("s") or {})
            url = src.get("u") or src.get("gif") or src.get("mp4")
            if url:
                out.append((f"gallery_{i:02d}", url.replace("&amp;", "&")))
    elif kind == "image":
        out.append(("image_01", s.url))
    else:
        # link / text posts sometimes carry a preview image
        try:
            prev = (getattr(s, "preview", None) or {}).get("images") or []
            if prev:
                url = prev[0]["source"]["url"].replace("&amp;", "&")
                out.append(("preview_01", url))
        except Exception:
            pass
    return out


def guess_extension(url, content_type):
    path = url.split("?")[0].lower()
    for ext in IMAGE_EXTENSIONS:
        if path.endswith(ext):
            return ".jpg" if ext == ".jpeg" else ext
    ct = (content_type or "").lower()
    if "png" in ct:
        return ".png"
    if "gif" in ct:
        return ".gif"
    if "webp" in ct:
        return ".webp"
    return ".jpg"


def download_image(url, dest_without_ext, cfg, logger):
    def _get():
        r = requests.get(url, headers={"User-Agent": cfg["user_agent"]}, timeout=30)
        if r.status_code == 429:
            raise requests.exceptions.RequestException("429 from image host")
        r.raise_for_status()
        return r

    r = with_retries(_get, f"download {url}", cfg["max_retries"], logger)
    ext = guess_extension(url, r.headers.get("Content-Type"))
    dest = dest_without_ext.with_suffix(ext)
    dest.write_bytes(r.content)
    return dest


def collect_comments(submission, limit, cfg, logger):
    """Top comments (by score) of a post, skipping deleted/removed, with reply level."""
    def _load():
        submission.comment_sort = "top"
        submission.comments.replace_more(limit=0)   # no extra requests for 'load more'
        return submission.comments.list()

    all_comments = with_retries(_load, f"comments of {submission.id}", cfg["max_retries"], logger)
    rows = []
    for c in all_comments:
        body = (getattr(c, "body", "") or "").strip()
        if getattr(c, "author", None) is None or body in DELETED_MARKERS or not body:
            continue
        rows.append({
            "comment_id": c.id,
            "text": body,
            "score": int(getattr(c, "score", 0) or 0),
            "reply_level": int(getattr(c, "depth", 0) or 0),   # 0 = top-level comment
            "parent_id": getattr(c, "parent_id", ""),
            "date_utc": utc_date(c.created_utc).strftime("%Y-%m-%d %H:%M:%S"),
        })
    rows.sort(key=lambda r: r["score"], reverse=True)
    return rows[:limit]


def save_post(sub_name, s, cfg, out_root, index_path, logger):
    created = utc_date(s.created_utc)
    folder = out_root / safe_name(sub_name) / f"{created:%Y-%m-%d}_{s.id}_{safe_name(s.title, 50)}"
    folder.mkdir(parents=True, exist_ok=True)
    images_dir = folder / "images"
    images_dir.mkdir(exist_ok=True)

    kind = classify(s)
    post = {
        "post_id": s.id,
        "subreddit": sub_name,
        "title": s.title,
        "text": s.selftext if getattr(s, "is_self", False) else "",
        "score": int(s.score or 0),
        "upvote_ratio": getattr(s, "upvote_ratio", None),
        "num_comments": int(s.num_comments or 0),
        "date_utc": created.strftime("%Y-%m-%d %H:%M:%S"),
        "link": f"https://www.reddit.com{s.permalink}",
        "url": getattr(s, "url", ""),
        "post_type": kind,
        "video_link": video_link(s) if kind == "video" else "",
        "flair": getattr(s, "link_flair_text", None),
        "author": str(s.author) if getattr(s, "author", None) else "",
        "over_18": bool(getattr(s, "over_18", False)),
    }

    saved_images = []
    if cfg["download_images"]:
        for name, url in image_urls(s):
            try:
                dest = download_image(url, images_dir / name, cfg, logger)
                saved_images.append(dest.name)
                time.sleep(cfg["image_delay_seconds"])
            except Exception as e:
                logger.warning(f"  image skipped ({name}): {type(e).__name__}: {e}")
    if cfg["download_thumbnails"]:
        thumb = getattr(s, "thumbnail", "") or ""
        if thumb.startswith("http"):
            try:
                dest = download_image(thumb, images_dir / "thumbnail", cfg, logger)
                saved_images.append(dest.name)
            except Exception as e:
                logger.warning(f"  thumbnail skipped: {type(e).__name__}: {e}")
    post["images_saved"] = saved_images

    comments = collect_comments(s, cfg["comments_per_post"], cfg, logger)

    (folder / "post.json").write_text(json.dumps(post, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "comments.json").write_text(json.dumps(comments, ensure_ascii=False, indent=2), encoding="utf-8")

    append_index_row(index_path, {
        "subreddit": sub_name,
        "title": s.title,
        "score": post["score"],
        "comments": post["num_comments"],
        "link": post["link"],
        "folder_path": str(folder.relative_to(out_root)),
        "post_id": s.id,
        "date_utc": post["date_utc"],
        "post_type": kind,
        "images_saved": len(saved_images),
    })
    return len(comments), len(saved_images)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def main():
    cfg = read_config()
    out_root = Path(cfg["output_folder"]).resolve()
    setup_logging(out_root)
    logger = logging.getLogger("collector")
    progress = Progress(out_root / "progress.json")
    index_path = out_root / "index.csv"

    reddit = praw.Reddit(
        client_id=cfg["client_id"],
        client_secret=cfg["client_secret"],
        user_agent=cfg["user_agent"],
        ratelimit_seconds=600,   # let PRAW wait on its own when Reddit asks for it
    )
    reddit.read_only = True

    logger.info(f"Start. Subreddits: {', '.join(cfg['subreddits'])} | top of: {cfg['time_range']} | "
                f"posts/subreddit: {cfg['posts_per_subreddit']} | comments/post: {cfg['comments_per_post']}")

    total_new = 0
    for sub_name in cfg["subreddits"]:
        logger.info(f"=== r/{sub_name} ===")
        subreddit = reddit.subreddit(sub_name)

        def _listing():
            return list(subreddit.top(time_filter=cfg["time_range"], limit=cfg["posts_per_subreddit"]))

        try:
            submissions = with_retries(_listing, f"listing r/{sub_name}", cfg["max_retries"], logger)
        except (prawcore.exceptions.NotFound, prawcore.exceptions.Redirect):
            logger.error(f"r/{sub_name} does not exist or is not reachable. Skipped.")
            continue
        except prawcore.exceptions.Forbidden:
            logger.error(f"r/{sub_name} is private or quarantined. Skipped.")
            continue

        done_before = sum(1 for s in submissions if progress.is_done(sub_name, cfg["time_range"], s.id))
        logger.info(f"{len(submissions)} posts in the listing, {done_before} already saved earlier.")

        for n, s in enumerate(submissions, start=1):
            if progress.is_done(sub_name, cfg["time_range"], s.id):
                continue
            if is_removed_submission(s):
                logger.info(f"[{n}/{len(submissions)}] skipped (deleted/removed): {s.id}")
                progress.mark(sub_name, cfg["time_range"], s.id)
                continue
            try:
                n_comments, n_images = save_post(sub_name, s, cfg, out_root, index_path, logger)
                progress.mark(sub_name, cfg["time_range"], s.id)
                total_new += 1
                logger.info(f"[{n}/{len(submissions)}] saved: {s.title[:60]!r}  "
                            f"(score {s.score}, {n_comments} comments, {n_images} images)")
            except KeyboardInterrupt:
                logger.info("Stopped by user. Run again to continue from here.")
                return
            except Exception as e:
                logger.error(f"[{n}/{len(submissions)}] failed {s.id}: {type(e).__name__}: {e}. "
                             f"It will be retried on the next run.")
            time.sleep(cfg["delay_seconds"])

    logger.info(f"Done. {total_new} new posts saved. Output: {out_root}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped by user. Run again to continue from where it stopped.")
