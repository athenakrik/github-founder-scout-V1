# GitHub Founder Scout

Identify emerging founders by analyzing GitHub activity. Built for early-stage VC funds.

## What it does

1. **Searches** GitHub for repos created in the last 8 months with 100+ stars
2. **Scores** each repo on stars, commit velocity, README quality, and founder profile
3. **Analyzes** each README using Claude to classify project type and assess novelty + clarity
4. **Ranks** founders by a composite `founder_score` (0–100)
5. **Outputs** a ranked CSV and an interactive web dashboard

Repos under 30 days old with 100+ stars are flagged as 🚀 **rockets** — the highest-signal finds.

---

## Quick start

### 1. Install dependencies

```bash
pip install requests anthropic
```

### 2. Set environment variables

```bash
export GITHUB_TOKEN=ghp_your_token_here
export ANTHROPIC_API_KEY=sk-ant-your_key_here
```

- Get a GitHub token at https://github.com/settings/tokens (no special scopes needed — public data only)
- Get an Anthropic API key at https://console.anthropic.com

### 3. Run

```bash
# Quick smoke-test (20 repos, good for verifying everything works)
python run.py --test

# Full run (up to 500 repos — takes ~30–60 min depending on API rate limits)
python run.py

# Custom repo count
python run.py --max-repos 100

# Re-score without re-scraping (useful after tweaking the scoring prompt)
python run.py --skip-scrape

# Re-open dashboard with existing data (no API calls)
python run.py --skip-score --skip-scrape
```

The dashboard opens automatically at `http://localhost:8080/dashboard.html`.
The ranked CSV is written to `output/ranked_founders.csv`.

---

## Project structure

```
github-scout/
├── scraper.py          GitHub API search + enrichment
├── scorer.py           Anthropic README analysis + score computation
├── dashboard.html      Local web UI
├── run.py              Main entry point
├── cache/              README + user profile cache (avoids re-fetching)
├── output/
│   ├── repos_raw.json      Raw scraped data
│   ├── repos_scored.json   Scored + ranked data (loaded by dashboard)
│   └── ranked_founders.csv Final output
└── README.md
```

---

## Scoring formula

| Component | Weight | Notes |
|-----------|--------|-------|
| Stars (log-normalized) | 20% | log₁₀ scale: 100★ = 0.5, 10k★ = 1.0 |
| Commit frequency | 20% | Commits/month; 50 cpm = max |
| README clarity (1–10) | 20% | From Claude analysis |
| README novelty (1–10) | 20% | From Claude analysis |
| Founder profile | 10% | Repos count + followers (log) |
| Traction signals | 10% | Revenue/users/demo/is_company flags |
| 🚀 Rocket bonus | ×1.1 | < 30 days old, 100+ stars |

---

## Dashboard features

- **Sortable** by any column
- **Filter** by project type, min score, rockets, companies, traction
- **Search** by repo name, owner, language, or summary
- **Expand** any row to see the AI summary, red flags, and founder details
- **Shortlist** — save interesting founders (persisted in localStorage)
- **Export** visible rows or shortlist as CSV

---

## Model

README analysis uses `claude-sonnet-4-5-20251001`. Update the `ANTHROPIC_MODEL` constant in `scorer.py` to use a different model.

---

## Rate limits

- **GitHub**: 5,000 requests/hour with a token. The scraper sleeps automatically when the limit is low.
- **Anthropic**: The scorer adds a small delay between calls. If you hit rate limits, increase the `time.sleep()` in `scorer.py`.
- **Caching**: README content, user profiles, and README analyses are all cached in `cache/`. Re-runs only fetch new data.

---

## Tips

- Run `--test` first to verify your tokens are working before a full run
- The `cache/` directory persists between runs — delete it only if you want fresh data
- Repos marked 🚀 (rocket) are the highest-priority finds: lots of stars, very young
- Founders with 5+ public repos are flagged with a score boost — prolific builders are interesting even at lower star counts
- A low `clarity_score` (≤ 3) is a red flag: good founders write clear READMEs
