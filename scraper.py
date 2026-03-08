"""
scraper.py — GitHub API search, data collection, and README caching.
Fetches repos created in the last 8 months with 100+ stars, enriches
each with commit frequency, founder profile, and README content.
"""

import os
import json
import time
import base64
import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

CACHE_DIR = Path("cache")
OUTPUT_DIR = Path("output")

GITHUB_API = "https://api.github.com"


# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------

def setup_dirs():
    CACHE_DIR.mkdir(exist_ok=True)
    OUTPUT_DIR.mkdir(exist_ok=True)


def get_headers():
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        raise ValueError("GITHUB_TOKEN environment variable is not set.")
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


# ---------------------------------------------------------------------------
# Rate-limit-aware HTTP client
# ---------------------------------------------------------------------------

def _sleep_until_reset(reset_ts: int, label: str = ""):
    wait = max(0, reset_ts - time.time()) + 5
    print(f"  [rate-limit{' ' + label if label else ''}] sleeping {wait:.0f}s …")
    time.sleep(wait)


def github_get(url: str, headers: dict, params: dict = None, max_retries: int = 4):
    """GET with automatic rate-limit handling and exponential back-off."""
    for attempt in range(max_retries):
        try:
            resp = requests.get(url, headers=headers, params=params, timeout=30)
        except requests.RequestException as exc:
            print(f"  [network] {exc}; attempt {attempt + 1}/{max_retries}")
            time.sleep(2 ** attempt)
            continue

        remaining = int(resp.headers.get("X-RateLimit-Remaining", 999))
        reset_ts = int(resp.headers.get("X-RateLimit-Reset", time.time() + 60))

        if resp.status_code == 200:
            # Proactively pause when close to exhaustion
            if remaining < 20:
                _sleep_until_reset(reset_ts, f"remaining={remaining}")
            return resp

        if resp.status_code in (403, 429):
            _sleep_until_reset(reset_ts, "403/429")
            continue  # retry

        if resp.status_code == 202:
            # Stats endpoint is still computing
            return resp

        if resp.status_code == 404:
            return None  # not found — caller handles

        if resp.status_code == 422:
            # GitHub search pagination cap hit
            return None

        # Other errors — back off and retry
        print(f"  [HTTP {resp.status_code}] {url} (attempt {attempt + 1})")
        time.sleep(2 ** attempt)

    return None


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

def _search_page(headers, query, sort, page, per_page=100):
    resp = github_get(
        f"{GITHUB_API}/search/repositories",
        headers,
        params={"q": query, "sort": sort, "order": "desc",
                "per_page": per_page, "page": page},
    )
    if resp is None:
        return []
    data = resp.json()
    return data.get("items", [])


def search_repos(headers, max_repos=500):
    """
    Pull repos matching our criteria using a few complementary queries:
      1. Recently created (last 8 months) with 100+ stars, sorted by stars
      2. Same window sorted by recently-updated (catches activity spikes)
      3. Narrow window (last 30 days) — the "rockets"

    GitHub's search API caps at 1 000 results per query (10 pages × 100).
    We stay well under that and deduplicate.
    """
    now = datetime.now(timezone.utc)
    date_8mo = (now - timedelta(days=240)).strftime("%Y-%m-%d")
    date_1mo = (now - timedelta(days=30)).strftime("%Y-%m-%d")

    queries = [
        (f"stars:>100 created:>{date_8mo}", "stars"),
        (f"stars:>100 created:>{date_8mo}", "updated"),
        (f"stars:>100 created:>{date_1mo}", "stars"),   # rockets
    ]

    seen: set[str] = set()
    all_repos: list[dict] = []

    for query, sort in queries:
        if len(all_repos) >= max_repos:
            break
        print(f"  query: {query!r}  sort={sort}")
        for page in range(1, 11):   # max 10 pages per query
            if len(all_repos) >= max_repos:
                break
            items = _search_page(headers, query, sort, page)
            if not items:
                break
            for item in items:
                fn = item["full_name"]
                if fn not in seen:
                    seen.add(fn)
                    all_repos.append(item)
            print(f"    page {page}: +{len(items)} → total {len(all_repos)}")
            time.sleep(0.8)   # stay well under 5k/hr

    return all_repos[:max_repos]


# ---------------------------------------------------------------------------
# Per-repo enrichment
# ---------------------------------------------------------------------------

def get_commit_frequency(headers, owner, repo):
    """
    Average commits per month over the last 3 months.
    Uses the weekly commit-activity stats endpoint.
    """
    url = f"{GITHUB_API}/repos/{owner}/{repo}/stats/commit_activity"
    resp = github_get(url, headers)
    if resp is None:
        return 0.0

    # 202 means GitHub is computing — wait and retry once
    if resp.status_code == 202:
        time.sleep(4)
        resp = github_get(url, headers)
        if resp is None or resp.status_code != 200:
            return 0.0

    try:
        weekly = resp.json()
        if not isinstance(weekly, list) or not weekly:
            return 0.0
        recent = weekly[-12:]  # last 12 weeks ≈ 3 months
        total = sum(w.get("total", 0) for w in recent)
        return round(total / 3, 1)
    except Exception:
        return 0.0


def get_founder_profile(headers, username: str) -> dict:
    """Fetch GitHub user profile, with a file-based cache."""
    cache_file = CACHE_DIR / f"user__{username}.json"
    if cache_file.exists():
        try:
            return json.loads(cache_file.read_text())
        except Exception:
            pass

    resp = github_get(f"{GITHUB_API}/users/{username}", headers)
    if resp is None:
        return {"repos": 0, "followers": 0}

    d = resp.json()
    profile = {
        "repos":       d.get("public_repos", 0),
        "followers":   d.get("followers", 0),
        "name":        d.get("name", ""),
        "company":     d.get("company", ""),
        "bio":         d.get("bio", ""),
        "location":    d.get("location", ""),
        "blog":        d.get("blog", ""),
        "twitter":     d.get("twitter_username", ""),
        "avatar_url":  d.get("avatar_url", ""),
        "created_at":  d.get("created_at", ""),
    }
    cache_file.write_text(json.dumps(profile))
    return profile


def fetch_readme(headers, owner, repo) -> str:
    """
    Fetch the decoded README text.  Results are cached locally so re-runs
    never re-hit the network for the same repo.
    """
    safe_name = f"{owner}__{repo}".replace("/", "_")
    cache_file = CACHE_DIR / f"{safe_name}__readme.md"

    if cache_file.exists():
        try:
            return cache_file.read_text(encoding="utf-8", errors="replace")
        except Exception:
            pass

    # Try raw content first (much faster)
    raw_headers = {**headers, "Accept": "application/vnd.github.raw+json"}
    resp = github_get(
        f"{GITHUB_API}/repos/{owner}/{repo}/readme",
        raw_headers,
    )

    if resp is None:
        cache_file.write_text("")
        return ""

    # If we got a JSON envelope instead of raw text, decode base64
    content_type = resp.headers.get("Content-Type", "")
    if "json" in content_type and resp.status_code == 200:
        try:
            data = resp.json()
            encoded = data.get("content", "")
            text = base64.b64decode(encoded).decode("utf-8", errors="replace")
        except Exception:
            text = resp.text
    else:
        text = resp.text if resp.status_code == 200 else ""

    cache_file.write_text(text, encoding="utf-8", errors="replace")
    return text


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def days_old(iso_ts: str) -> int:
    try:
        created = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        return max(0, (datetime.now(timezone.utc) - created).days)
    except Exception:
        return 9999


def is_rocket(repo: dict) -> bool:
    """< 30 days old and ≥ 100 stars — the most interesting signal."""
    return (
        days_old(repo.get("created_at", "")) < 30
        and repo.get("stargazers_count", 0) >= 100
    )


def star_velocity(repo: dict) -> float:
    """Stars per day since creation (proxy for growth rate)."""
    age = max(1, days_old(repo.get("created_at", "")))
    return round(repo.get("stargazers_count", 0) / age, 2)


# ---------------------------------------------------------------------------
# Main collection loop
# ---------------------------------------------------------------------------

def collect_repos(max_repos: int = 500, test_mode: bool = False) -> list[dict]:
    """
    Full pipeline: search → enrich → cache → save.
    In test_mode the first 20 results are processed and returned.
    """
    setup_dirs()
    headers = get_headers()

    if test_mode:
        max_repos = 20
        print(f"=== TEST MODE: collecting up to {max_repos} repos ===")
    else:
        print(f"=== Collecting up to {max_repos} repos ===")

    raw_repos = search_repos(headers, max_repos=max_repos)
    print(f"\nFound {len(raw_repos)} unique repos to enrich.\n")

    enriched: list[dict] = []

    for i, repo in enumerate(raw_repos):
        owner = repo["owner"]["login"]
        name  = repo["name"]
        full  = repo["full_name"]
        print(f"[{i+1:>3}/{len(raw_repos)}] {full}")

        # Commit frequency
        cpm = get_commit_frequency(headers, owner, name)
        time.sleep(0.4)

        # Founder profile
        profile = get_founder_profile(headers, owner)
        time.sleep(0.4)

        # README
        readme = fetch_readme(headers, owner, name)
        time.sleep(0.4)

        age = days_old(repo.get("created_at", ""))
        rocket = is_rocket(repo)
        velocity = star_velocity(repo)

        if rocket:
            print(f"        🚀  ROCKET  — {repo['stargazers_count']} stars, {age} days old")

        enriched.append({
            # Identity
            "full_name":          full,
            "name":               name,
            "owner":              owner,
            "html_url":           repo.get("html_url", ""),
            "description":        repo.get("description", "") or "",
            "homepage":           repo.get("homepage", "") or "",
            # Metrics
            "stars":              repo.get("stargazers_count", 0),
            "forks":              repo.get("forks_count", 0),
            "open_issues":        repo.get("open_issues_count", 0),
            "watchers":           repo.get("watchers_count", 0),
            "days_old":           age,
            "star_velocity":      velocity,
            "commits_per_month":  cpm,
            "is_rocket":          rocket,
            # Metadata
            "language":           repo.get("language", "") or "",
            "topics":             repo.get("topics", []),
            "license":            (repo.get("license") or {}).get("spdx_id", ""),
            "is_fork":            repo.get("fork", False),
            "created_at":         repo.get("created_at", ""),
            "updated_at":         repo.get("updated_at", ""),
            "pushed_at":          repo.get("pushed_at", ""),
            # Founder
            "founder_repos":      profile.get("repos", 0),
            "founder_followers":  profile.get("followers", 0),
            "founder_name":       profile.get("name", ""),
            "founder_bio":        profile.get("bio", ""),
            "founder_company":    profile.get("company", ""),
            "founder_location":   profile.get("location", ""),
            "founder_blog":       profile.get("blog", ""),
            "founder_twitter":    profile.get("twitter", ""),
            "founder_avatar":     profile.get("avatar_url", ""),
            # README (kept for scoring; stripped before final JSON)
            "readme":             readme,
        })

    # Persist
    out_path = OUTPUT_DIR / "repos_raw.json"
    out_path.write_text(
        json.dumps(enriched, indent=2, default=str), encoding="utf-8"
    )
    print(f"\nSaved {len(enriched)} repos → {out_path}")
    return enriched


# ---------------------------------------------------------------------------
# CLI entry-point (quick smoke-test)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    repos = collect_repos(test_mode=True)
    print(f"\nDone. Collected {len(repos)} repos.")
    rockets = [r for r in repos if r["is_rocket"]]
    if rockets:
        print(f"🚀  {len(rockets)} rocket(s):")
        for r in rockets:
            print(f"   {r['full_name']}  {r['stars']} ★  {r['days_old']}d old")
