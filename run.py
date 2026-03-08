"""
run.py — Main entry point for GitHub Founder Scout.

Workflow:
  1. Scrape GitHub for repos (scraper.py)
  2. Score each repo via Anthropic API (scorer.py)
  3. Export ranked_founders.csv
  4. Start a local HTTP server and open the dashboard in your browser

Usage:
  python run.py                     # full run (up to 500 repos)
  python run.py --test              # quick smoke-test (20 repos)
  python run.py --skip-scrape       # re-score existing repos_raw.json
  python run.py --skip-score        # re-open dashboard with existing data
  python run.py --max-repos 100     # custom repo count
"""

import argparse
import http.server
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path


# ── arg parsing ──────────────────────────────────────────────────────────────

def parse_args():
    p = argparse.ArgumentParser(
        description="GitHub Founder Scout — discover emerging founders via GitHub activity.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("\nUsage:")[1] if "\nUsage:" in __doc__ else "",
    )
    p.add_argument("--test",        action="store_true",
                   help="Quick smoke-test: collect only 20 repos")
    p.add_argument("--max-repos",   type=int, default=500, metavar="N",
                   help="Maximum repos to collect (default: 500)")
    p.add_argument("--skip-scrape", action="store_true",
                   help="Skip scraping; use existing output/repos_raw.json")
    p.add_argument("--skip-score",  action="store_true",
                   help="Skip scoring; use existing output/repos_scored.json")
    p.add_argument("--port",        type=int, default=8080, metavar="PORT",
                   help="Dashboard HTTP server port (default: 8080)")
    p.add_argument("--no-browser",  action="store_true",
                   help="Don't auto-open browser")
    return p.parse_args()


# ── environment checks ───────────────────────────────────────────────────────

def check_env(skip_scrape: bool, skip_score: bool):
    errors = []
    if not skip_scrape and not os.environ.get("GITHUB_TOKEN"):
        errors.append("GITHUB_TOKEN is not set.")
    if not skip_score and not os.environ.get("ANTHROPIC_API_KEY"):
        errors.append("ANTHROPIC_API_KEY is not set.")
    if errors:
        print("ERROR — missing environment variables:")
        for e in errors:
            print(f"  • {e}")
        print("\nSet them and re-run:")
        print("  export GITHUB_TOKEN=ghp_…")
        print("  export ANTHROPIC_API_KEY=sk-ant-…")
        sys.exit(1)


# ── local HTTP server ─────────────────────────────────────────────────────────

class _SilentHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass  # suppress access logs


def start_server(port: int) -> http.server.HTTPServer:
    """Serve the project root on `port` in a background thread."""
    root = str(Path(__file__).resolve().parent)
    os.chdir(root)

    server = http.server.HTTPServer(("localhost", port), _SilentHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server


# ── banner helpers ────────────────────────────────────────────────────────────

def banner(title: str):
    line = "─" * 52
    print(f"\n{line}")
    print(f"  {title}")
    print(f"{line}")


def summarise(repos: list[dict]):
    if not repos:
        return
    top5 = sorted(repos, key=lambda r: r.get("founder_score", 0), reverse=True)[:5]
    rockets = [r for r in repos if r.get("is_rocket")]
    print(f"\n  Scored {len(repos)} repos  |  {len(rockets)} rocket(s)")
    print(f"\n  Top 5 by founder_score:")
    for i, r in enumerate(top5, 1):
        rocket = "🚀" if r.get("is_rocket") else "  "
        score  = r.get("founder_score", 0)
        print(f"    {i}. {rocket} {score:>5.1f}  {r['full_name']}")


# ── main ──────────────────────────────────────────────────────────────────────

def main():
    args = parse_args()
    check_env(args.skip_scrape, args.skip_score)

    # ── Step 1: Scrape ────────────────────────────────────────────────────────
    if not args.skip_scrape:
        banner("STEP 1 / 3  —  Scraping GitHub")
        from scraper import collect_repos
        collect_repos(
            max_repos=args.max_repos,
            test_mode=args.test,
        )
    else:
        raw_path = Path("output/repos_raw.json")
        if not raw_path.exists():
            print("ERROR: output/repos_raw.json not found. Remove --skip-scrape or run scraper.py first.")
            sys.exit(1)
        print(f"Skipping scrape — using {raw_path}")

    # ── Step 2: Score ─────────────────────────────────────────────────────────
    if not args.skip_score:
        banner("STEP 2 / 3  —  Scoring with Anthropic API")
        from scorer import score_repos
        repos = score_repos()
        summarise(repos)
    else:
        import json
        scored_path = Path("output/repos_scored.json")
        if not scored_path.exists():
            print("ERROR: output/repos_scored.json not found. Remove --skip-score or run scorer.py first.")
            sys.exit(1)
        repos = json.loads(scored_path.read_text())
        print(f"Skipping score — loaded {len(repos)} repos from {scored_path}")
        summarise(repos)

    # ── Step 3: Dashboard ─────────────────────────────────────────────────────
    banner("STEP 3 / 3  —  Launching Dashboard")

    try:
        server = start_server(args.port)
    except OSError as e:
        print(f"Could not bind to port {args.port}: {e}")
        print("Try a different port:  python run.py --port 8081")
        sys.exit(1)

    url = f"http://localhost:{args.port}/dashboard.html"
    print(f"\n  Dashboard → {url}")
    print(f"  CSV       → output/ranked_founders.csv")
    print(f"\n  Press Ctrl+C to stop.\n")

    if not args.no_browser:
        time.sleep(0.5)  # give server a moment
        webbrowser.open(url)

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nShutting down server…")
        server.shutdown()


if __name__ == "__main__":
    main()
