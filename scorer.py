"""
scorer.py — README analysis via Anthropic API + founder_score computation.

Formula (0-100):
  Stars (log-normalized)        20 %
  Commit frequency              20 %
  README clarity_score (1-10)   20 %
  README novelty_score (1-10)   20 %
  Founder repos + followers     10 %
  Traction / company signals    10 %
  Rocket bonus                  up to +10 % multiplicative
"""

import csv
import json
import math
import os
import re
import time
from pathlib import Path

import anthropic

CACHE_DIR  = Path("cache")
OUTPUT_DIR = Path("output")

# Model the user requested; update here if the ID changes.
ANTHROPIC_MODEL = "claude-sonnet-4-6"

VALID_TYPES = [
    "New Agent/AI",
    "Developer Tool",
    "Infrastructure/OSS",
    "SaaS/Consumer",
    "Deep Tech",
    "Internal Tool",
    "Wrapper/Derivative",
    "Other",
]

README_ANALYSIS_PROMPT = """\
You are a rigorous VC analyst evaluating early-stage GitHub projects for investment potential.

Your job: read the README below and return **only** a valid JSON object — no markdown fences, no explanation.

Repository: {repo}
Description: {description}

README (truncated to ~3 000 chars):
---
{readme}
---

Return this exact JSON shape:
{{
  "project_type": "<one of the valid types>",
  "novelty_score": <integer 1-10>,
  "clarity_score": <integer 1-10>,
  "traction_signals": <true|false>,
  "has_demo": <true|false>,
  "is_company": <true|false>,
  "summary": "<2 sentences: what it is and why it might matter>",
  "red_flags": "<comma-separated concerns, or empty string>"
}}

Valid project_type values (pick exactly one):
  "New Agent/AI"         — genuinely novel AI agent architecture, NOT just OpenAI/Claude API usage
  "Developer Tool"       — tooling, libraries, CLIs for other engineers
  "Infrastructure/OSS"   — databases, runtimes, platforms, OSS frameworks
  "SaaS/Consumer"        — end-user product or B2B SaaS
  "Deep Tech"            — novel hardware, biotech, cryptography, compilers, etc.
  "Internal Tool"        — appears to be a company's internal tool open-sourced
  "Wrapper/Derivative"   — primarily wraps another service/library with thin differentiation
  "Other"                — doesn't fit above categories

Scoring guidance — BE CRITICAL:
  novelty_score:
    1-3  Obvious clone, thin wrapper, or "X but with AI" with no real differentiation
    4-6  Incremental improvement on existing approach; ideas worth watching
    7-9  Genuinely different take on a problem; hard to replicate quickly
    10   Rare: breakthrough idea or execution that didn't exist 12 months ago
  clarity_score:
    1-3  Vague buzzwords, no clear problem statement, or README < 100 words
    4-6  Explains what it does but not the "why" or who benefits
    7-9  Clear problem, solution, and audience; good technical depth
    10   Exceptional writing: concise, specific, opinionated, with real examples
  PENALISE:
    — "a tool that uses AI to…" with zero specifics
    — No installation instructions, no usage examples
    — Claims like "everything" or "any use case"
    — Suspiciously polished marketing copy with no technical substance
    — Repos whose description is entirely in a non-English language with no translation
  REWARD:
    — Specific benchmarks or comparisons to alternatives
    — Honest discussion of limitations
    — Unusual technical approaches or novel problem framings
    — Evidence of real users (issues, PRs, stars relative to age)
  traction_signals: true if README mentions paying users, revenue, waitlist, active community, or .com domain
  has_demo: true if there is a link to a demo, live product, video, or screenshots
  is_company: true if this clearly belongs to a real company/startup (not a personal weekend project)
"""


# ---------------------------------------------------------------------------
# Anthropic call
# ---------------------------------------------------------------------------

def _default_analysis() -> dict:
    return {
        "project_type": "Other",
        "novelty_score": 3,
        "clarity_score": 3,
        "traction_signals": False,
        "has_demo": False,
        "is_company": False,
        "summary": "Analysis unavailable.",
        "red_flags": "Could not analyze README",
    }


def _sanitize(result: dict) -> dict:
    return {
        "project_type":    result.get("project_type") if result.get("project_type") in VALID_TYPES else "Other",
        "novelty_score":   max(1, min(10, int(result.get("novelty_score", 3)))),
        "clarity_score":   max(1, min(10, int(result.get("clarity_score", 3)))),
        "traction_signals": bool(result.get("traction_signals", False)),
        "has_demo":        bool(result.get("has_demo", False)),
        "is_company":      bool(result.get("is_company", False)),
        "summary":         str(result.get("summary", ""))[:600],
        "red_flags":       str(result.get("red_flags", ""))[:400],
    }


def analyze_readme(client: anthropic.Anthropic, readme: str, repo: str, description: str) -> dict:
    """Call the Anthropic API to analyse one README.  Results are cached."""
    safe = repo.replace("/", "__")
    cache_file = CACHE_DIR / f"{safe}__analysis.json"

    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text())
            return _sanitize(cached)
        except Exception:
            pass

    # Empty / trivially short README — give it rock-bottom scores
    if not readme or len(readme.strip()) < 80:
        result = {
            **_default_analysis(),
            "clarity_score": 1,
            "novelty_score": 1,
            "red_flags": "Missing or extremely short README — poor founder signal",
        }
        cache_file.write_text(json.dumps(result))
        return result

    truncated = readme[:3200]

    prompt = README_ANALYSIS_PROMPT.format(
        repo=repo,
        description=description or "No description provided.",
        readme=truncated,
    )

    for attempt in range(3):
        try:
            message = client.messages.create(
                model=ANTHROPIC_MODEL,
                max_tokens=600,
                messages=[{"role": "user", "content": prompt}],
            )
            raw = message.content[0].text.strip()

            # Strip optional markdown fences
            raw = re.sub(r"^```[a-z]*\n?", "", raw)
            raw = re.sub(r"\n?```$", "", raw)

            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if not match:
                print(f"    [scorer] no JSON found in response for {repo}")
                continue

            parsed = json.loads(match.group())
            result = _sanitize(parsed)
            cache_file.write_text(json.dumps(result))
            return result

        except json.JSONDecodeError as exc:
            print(f"    [scorer] JSON parse error for {repo}: {exc}")
        except anthropic.RateLimitError:
            wait = 30 * (attempt + 1)
            print(f"    [scorer] Anthropic rate limit — sleeping {wait}s")
            time.sleep(wait)
        except anthropic.APIError as exc:
            print(f"    [scorer] Anthropic API error for {repo}: {exc}")
            time.sleep(5)

    result = _default_analysis()
    cache_file.write_text(json.dumps(result))
    return result


# ---------------------------------------------------------------------------
# Score computation
# ---------------------------------------------------------------------------

def compute_founder_score(repo: dict, analysis: dict) -> float:
    """
    Returns a float 0–100.

    Weights:
      stars (log)           20 %
      commits/month         20 %
      clarity_score (1-10)  20 %
      novelty_score (1-10)  20 %
      founder profile       10 %
      traction signals      10 %
      rocket bonus          up to +10 % multiplicative cap
    """
    # 1. Stars — log₁₀ scale:  100★ → 0.50,  1k★ → 0.75,  10k★ → 1.00
    stars = max(0, repo.get("stars", 0))
    star_score = min(1.0, math.log10(max(stars, 1)) / 4)

    # 2. Commit frequency — 50 cpm = excellent (1.0)
    cpm = repo.get("commits_per_month", 0)
    commit_score = min(1.0, cpm / 50)

    # 3–4. README scores (1-10 → 0-1)
    clarity  = (analysis.get("clarity_score", 1) - 1) / 9
    novelty  = (analysis.get("novelty_score", 1) - 1) / 9

    # 5. Founder profile
    #    - 20 public repos = solid (repo component saturates at 1.0)
    #    - 1 000 followers = credible (log scale)
    #    - Prolific-founder bonus: 5+ repos → slight extra weight
    f_repos     = repo.get("founder_repos", 0)
    f_followers = repo.get("founder_followers", 0)
    repo_part       = min(1.0, f_repos / 20)
    follower_part   = min(1.0, math.log10(max(f_followers, 1)) / 3)
    founder_score   = repo_part * 0.45 + follower_part * 0.55
    # Bonus for very prolific founder (5+ repos)
    if f_repos >= 5:
        founder_score = min(1.0, founder_score * 1.15)

    # 6. Traction / company signals
    traction = 0.0
    if analysis.get("traction_signals"):  traction += 0.45
    if analysis.get("is_company"):        traction += 0.35
    if analysis.get("has_demo"):          traction += 0.20
    traction = min(1.0, traction)

    # Weighted sum
    raw = (
        star_score   * 0.20 +
        commit_score * 0.20 +
        clarity      * 0.20 +
        novelty      * 0.20 +
        founder_score * 0.10 +
        traction     * 0.10
    )

    # Rocket bonus — early high-star repo; multiply by up to 1.10
    if repo.get("is_rocket"):
        raw = min(1.0, raw * 1.10)

    return round(raw * 100, 1)


# ---------------------------------------------------------------------------
# CSV export
# ---------------------------------------------------------------------------

CSV_FIELDS = [
    "rank", "founder_score", "full_name", "owner", "stars", "star_velocity",
    "commits_per_month", "is_rocket", "days_old",
    "project_type", "novelty_score", "clarity_score",
    "traction_signals", "has_demo", "is_company",
    "founder_repos", "founder_followers", "language",
    "created_at", "html_url", "homepage",
    "summary", "red_flags", "description",
]


def save_csv(repos: list[dict], path: Path = None):
    path = path or OUTPUT_DIR / "ranked_founders.csv"
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for rank, repo in enumerate(repos, 1):
            writer.writerow({**repo, "rank": rank})
    print(f"CSV saved → {path}")


# ---------------------------------------------------------------------------
# Main entry-point
# ---------------------------------------------------------------------------

def score_repos(repos: list[dict] = None) -> list[dict]:
    """
    Score repos.  If `repos` is None, loads from output/repos_raw.json.
    Saves output/repos_scored.json + output/ranked_founders.csv.
    """
    OUTPUT_DIR.mkdir(exist_ok=True)
    CACHE_DIR.mkdir(exist_ok=True)

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise ValueError("ANTHROPIC_API_KEY environment variable is not set.")

    client = anthropic.Anthropic(api_key=api_key)

    if repos is None:
        raw_path = OUTPUT_DIR / "repos_raw.json"
        if not raw_path.exists():
            raise FileNotFoundError(f"{raw_path} not found — run scraper.py first.")
        repos = json.loads(raw_path.read_text())

    print(f"Scoring {len(repos)} repos with model {ANTHROPIC_MODEL} …\n")
    scored: list[dict] = []

    for i, repo in enumerate(repos):
        full = repo.get("full_name", "unknown")
        print(f"[{i+1:>3}/{len(repos)}] {full}")

        readme      = repo.get("readme", "")
        description = repo.get("description", "") or ""

        analysis     = analyze_readme(client, readme, full, description)
        fscore       = compute_founder_score(repo, analysis)

        out = {k: v for k, v in repo.items() if k != "readme"}
        out["readme_length"] = len(readme)
        out.update(analysis)
        out["founder_score"] = fscore

        scored.append(out)
        print(f"         score={fscore:>5.1f}  type={analysis['project_type']}"
              f"  novelty={analysis['novelty_score']}  clarity={analysis['clarity_score']}")
        time.sleep(0.3)  # gentle pacing for Anthropic API

    # Sort best-first
    scored.sort(key=lambda x: x.get("founder_score", 0), reverse=True)

    # Persist
    scored_path = OUTPUT_DIR / "repos_scored.json"
    scored_path.write_text(json.dumps(scored, indent=2, default=str), encoding="utf-8")
    print(f"\nScored JSON saved → {scored_path}")

    save_csv(scored)
    return scored


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    results = score_repos()
    print(f"\nTop 10:")
    for repo in results[:10]:
        rocket = "🚀" if repo.get("is_rocket") else "  "
        print(f"  {rocket} {repo['founder_score']:>5.1f}  {repo['full_name']}")
