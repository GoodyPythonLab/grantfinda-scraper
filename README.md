# Grant Finda – opportunity collector

This is the backend for the **Grant Finda** Android app. It gathers funding opportunities that
Nigerians and Nigerian organisations can apply for:

- grants
- pitch competitions and prizes
- accelerators and incubators
- equity investment calls
- funded fellowships
- government and development funding programmes

It publishes them as static JSON files on GitHub Pages. A GitHub Actions workflow runs the
collector every 6 hours and commits any changes.

The data format is country-aware from day one. Each item has `country` (`"NG"` for now),
`scope` (`nigeria | africa | global`) and `eligible_countries` (ISO codes or `["ALL"]`). Adding
other African countries later means adding sources with a different `country`. The format does
not change.

## How it works

| Tier | Source | What happens |
|---|---|---|
| 1 | **Grants.gov API** (`search2` + `fetchOpportunity`, no key) | Keeps only opportunities open to foreign/non-US applicants, or unrestricted ones. Drops US-only calls, calls where foreign participants get no funding ("no exchange of funds", e.g. NASA ROSES), State Department calls for another country (agency `DOS-XXX` or a country in the title), unrestricted calls with no international focus, and stale forecasts. |
| 1 | **EU Funding & Tenders portal search API** | Calls that are open or forthcoming. Keeps NDICI-Global Europe calls, and calls whose text targets Africa, sub-Saharan Africa, Nigeria, low- and middle-income or developing countries, or the Global Gateway. Drops region-specific topics for other regions (e.g. "Capacity Building in Higher Education: Latin America"). |
| 2 | **Funder watchlist** (41 official pages) | Fetches each page, extracts the main text and hashes it. Only pages whose hash changed are processed again. Volatile lines such as "3 hours ago" or © lines are ignored. |
| 3 | **Aggregator RSS** (discovery only) | Stores facts and our own summary only. Looks for the funder's official link in each article. Skips jobs, courses, conferences and premium/paywalled posts. |
| 4 | **Organiser submissions** (`data/submissions.json`) | Hand-edited entries, merged like any other source. |

Each item is then **enriched**:

- **With Gemini** (when `GEMINI_API_KEY` is set):
  - Only new or changed items are sent.
  - Calls are spaced at least 7 s apart, with at most 40 per run (both configurable).
  - Watchlist and aggregator items get the AI budget first.
  - The reply must be strict JSON and is validated. An invalid reply is retried once, then
    rule-based extraction takes over.
  - Items processed by rules are re-sent to the AI on later runs, within the cap.
- **Rule-based**: regexes for amounts (₦/N/NGN, $/USD, €/EUR, £/GBP, "5 million", "30k"),
  deadlines, rolling calls, emails and application fees. Ambiguous dates such as 03/04/2027
  are never guessed. Summaries are short templates in our own words.
- **Verification**:
  - `verified`: the official link is on the funder's or a government's own domain (APIs and the
    watchlist).
  - `listed`: found via an aggregator, and an official page was found.
  - `unconfirmed`: no official page was found.
- **Red flags** (shown to users as short strings):
  - asks for a fee to apply or to release funds
  - asks for bank details, BVN, card or PIN
  - WhatsApp/Telegram is the only contact
  - promises "guaranteed" approval
  - uses government, CBN, presidential or celebrity names on a non-official domain
  - the only contact is a free email address
  - a very large amount with no clear funder

Finally the collector **merges** everything:

- drops items where `nigerians_eligible` is `false` (`null` is kept)
- removes duplicates by normalised title + funder, keeping the best-verified one
- removes items whose deadline has passed
- removes items with no deadline that have not been seen for 90 days
- sorts the items, caps them at 2,000 and writes them out

### Polite fetching

- robots.txt is respected:
  - no robots.txt (404) means the site is allowed
  - a 401/403 response, or a robots.txt that can't be reached, means the site is skipped for that run
- The two official APIs (Grants.gov, EU) skip the robots.txt check. robots.txt governs crawling
  web pages, these are documented public APIs, and api.grants.gov has no robots.txt (it answers
  every unknown path with 403). The delay, retry and User-Agent rules still apply to them.
- `Crawl-delay` is honoured, up to 10 s.
- There is a 1.5–2 s delay between requests to the same host.
- The User-Agent is `GrantFindaBot/1.0 (+<repo URL>)`. The repo URL is detected automatically in
  GitHub Actions.
- Each request has a 20 s timeout and at most 2 retries.
- At most 120 HTML pages are fetched per run.
- A failing source is logged and the run continues.

## Output files

All files are in `docs/`, UTF-8, with ₦/$/€ kept as-is:

| File | Content |
|---|---|
| `latest.json` | First 300 items: `{"updated_at", "count", "total", "page", "pages", "next": "page-2.json" or null, "items": [...]}` |
| `page-2.json`, `page-3.json`… | Next 300 each. Page files that are no longer needed are deleted. |
| `closing-soon.json` | Items with a deadline in the next 14 days, soonest first. |
| `config.json` | App/ad settings. Created once with sample values and **never overwritten**: edit it by hand. |

**Sort order**:
1. Items with a deadline in the next 60 days, soonest first.
2. Then everything else, newest `posted_at` first.

`posted_at` is in every item, so the app can also sort by newest.

**Stable output**: the same data gives byte-identical files.
- The file-level `updated_at` is the newest item change, not the run time.
- Items are written one per line, so git diffs stay small.

**Item fields**:
`id, title, funder, opportunity_type, sectors, applicant_types, scope, eligible_countries, nigerians_eligible, amount_min, amount_max, currency, amount_text, funding_model, deadline, rolling, application_fee, summary, eligibility_points, how_to_apply, official_url, source, source_url, verification, red_flags, posted_at, updated_at, country`.

`data/state.json` holds, for every item id it has seen (watchlist pages are ids starting with `wl-`):
- its content hash
- the first and last time it was seen
- whether it was enriched by AI or by rules
- a drop reason, if it was rejected

## Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Tests (no network, no key needed)
python -m pytest -q

# Rule-based run (no AI) into a scratch folder, leaving docs/ untouched
python -m grantfinda_collector --docs /tmp/gf/docs --state /tmp/gf/state.json --report /tmp/gf/report.json

# With Gemini
export GEMINI_API_KEY=YOUR_GEMINI_API_KEY
export GEMINI_MODEL=gemini-flash-latest   # optional
python -m grantfinda_collector

# Check the published files (the workflow runs this before committing)
python -m grantfinda_collector.validate docs

# Debug a single source
python -m grantfinda_collector --docs /tmp/gf/docs --state /tmp/gf/state.json --only "Hult Prize" -v
```

If no key is set, the collector logs a warning and runs fully rule-based. Summaries are then
simpler templates.

## Publish with GitHub Pages

1. Push this repository to GitHub.
2. Go to **Settings → Pages → Build and deployment**.
3. Set *Source* to "Deploy from a branch", *Branch* to `main` and *Folder* to `/docs`, then save.
4. Go to **Settings → Actions → General → Workflow permissions** and select "Read and write
   permissions". The workflow also sets `permissions: contents: write` itself.

The app reads these final URLs. Replace `<user>` with your GitHub username and `<repo>` with the
repository name:

- `https://<user>.github.io/<repo>/latest.json`
- `https://<user>.github.io/<repo>/closing-soon.json`
- `https://<user>.github.io/<repo>/config.json`
- next pages: `https://<user>.github.io/<repo>/page-2.json`, …

## Add the Gemini key

1. Get a key from Google AI Studio.
2. On GitHub, go to **Settings → Secrets and variables → Actions → New repository secret**.
3. Set the name to `GEMINI_API_KEY` and paste the key as the value.
4. Optional: to change the model, go to the **Variables** tab and add `GEMINI_MODEL` (for example
   `gemini-flash-latest`). If it isn't set, `ai.default_model` in `config/sources.yaml` is used.

Never commit the key. In code and docs it appears only as `YOUR_GEMINI_API_KEY`.

**Free-tier limits.** These are set in `config/sources.yaml` → `ai`:
- At most 40 calls per run × 4 runs a day = 160 calls a day.
- At least 7 s between calls.
- If Gemini answers HTTP 429 (quota) or rejects the key or model, AI is switched off for the rest
  of that run and rules take over.

## Run the workflow

`.github/workflows/collect.yml` ("Grant Finda – update opportunities"):
- **Schedule**: every 6 hours at minute 17 (UTC). You can also start it by hand from the
  **Actions** tab (*Run workflow*).
- **Overlap and timeout**: runs never overlap (`concurrency`), and each run times out after 45
  minutes.
- **Validation**: it checks the output with `python -m grantfinda_collector.validate docs`.
  Broken files are never committed.
- **Commits**: it commits `docs/` and `data/` only when they changed, with the message
  `Grant Finda bot: update opportunities [skip ci]`.

## Add a source

Everything is in `config/sources.yaml`. Each source has `name` (unique), `type`, `url`,
`country`, `scope` and `enabled`.

**Add a watchlist page**: pick the official page that announces the call. Programme pages work
better than homepages.

```yaml
  - name: Example Foundation Startup Grant
    type: watchlist
    url: https://www.example.org/startup-grant
    funder: Example Foundation
    opportunity_type: grant        # grant | pitch_competition | accelerator | equity_investment | fellowship | government_programme | prize
    applicant_types: [startup, sme]
    sectors: [agriculture]
    eligible_countries: [NG]       # or [ALL]
    scope: nigeria                 # nigeria | africa | global
    country: NG
    enabled: true
```

Before enabling a page, check it with:

```bash
python -m grantfinda_collector --docs /tmp/gf/docs --state /tmp/gf/state.json --only "Example Foundation Startup Grant" -v
```

**Add an RSS feed**: use `type: rss` with `url` (the feed) and `site` (the site's homepage). Read
the site's terms first. If they forbid automated use, add it with `enabled: false` and a comment
saying why.

**Grants.gov / EU queries**: edit `options.queries` under those sources.

**Organiser submissions**: add objects to `items` in `data/submissions.json`. The `_example`
entry shows the fields. Verification and red flags are always computed by the collector, never
taken from the submission.

## Notes on the sources

### Watchlist pages that could not be used

These were checked on 2026-12-13 and are kept in the config with `enabled: false`:

| Page | Problem |
|---|---|
| UNDP Nigeria, British Council Nigeria, U.S. Mission Nigeria grants page, Anzisha Prize, Afreximbank, NEXIM | HTTP 403 to bots |
| Development Bank of Nigeria | robots.txt itself returns 403, so it is treated as disallowed |
| NCDMB | robots.txt disallows the page |
| NITDA, Bank of Agriculture | Unreachable (connection error or timeout) |
| AfDB calls page | 404 |
| LSETF, Africa Prize for Engineering Innovation, timbuktoo (UNDP) | Rendered by JavaScript, so there is no text without a browser |

The U.S. Mission Nigeria's grants are still collected through Grants.gov (agency `DOS-NGA`).

### Aggregators and their terms

| Site | Status | Why |
|---|---|---|
| Opportunities for Africans | **enabled** | robots.txt allows the feed. No terms of use are published, only a privacy policy. |
| Opportunity Desk | **enabled** | robots.txt allows the feed. Its disclaimer has no clause against automated access. |
| Opportunities For Youth | **disabled** | The terms URL redirects to the homepage, and the site runs a "Content is protected" copy-protection plugin. We treat that as not wanting its content reused. |
| FundsforNGOs | **disabled** | Premium (paid) content model, and its terms pages return 403 to bots. |
| After School Africa | not added | Its feed was empty when checked. |

For every aggregator, we keep only facts (title, dates, amounts, eligibility) and our own summary,
and we link the funder's official page when the article gives one. Premium or members-only
content is never fetched.

## Grants.gov notice

This product uses the Grants.gov API but is not endorsed or certified by the U.S. Department of
Health and Human Services.

The EU data comes from the European Commission's Funding & Tenders portal. Commission content is
reusable under the Commission's reuse policy.
