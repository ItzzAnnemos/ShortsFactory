# ShortsFactory

A local-first **campaign clipping studio**: turn authorized long-form videos into vertical shorts, review them, publish through Buffer, and track ContentRewards-style submissions, deadlines and earnings — all from one app on your machine.

```
Campaign → Analyze → Review & approve → Publish (Buffer) → Confirm live → Submit before deadline → Track views & earnings
```

- **Clipping engine** (unchanged core): `yt-dlp` + `ffmpeg` render 9:16 `1080x1920` clips with optional burned-in captions. Analysis via the zero-key heatmap/transcript heuristic, Groq, Ollama or Gemini.
- **Campaigns**: requirements (durations, platforms, hashtags, caption text, branding, restrictions, deadline, CPM, budget, fee) and a list of source videos with a permission (`authorized` / `restricted` / `unverified`).
- **Campaign-aware analysis**: virality score (hook/flow/value/shareability) kept separate from campaign suitability (relevance, compliance estimate, opening impact, context completeness). Clips are checked for impossible timestamps, overlaps/duplicates, mid-sentence starts, missing context and unfinished endings.
- **Review**: approve/reject, edit title/captions/notes, trim & re-render, per-platform captions (TikTok, Instagram Reels, YouTube Shorts). Nothing can be published before it is approved.
- **Publishing**: per-platform payloads to Buffer, duplicate-post protection, independent per-channel results. A queued post is never treated as published.
- **Submissions**: one record per clip × campaign × platform × account, deadline countdown from the *confirmed* publication time, manual submit/approve/reject with full history. No ContentRewards API is assumed.
- **Earnings**: total vs eligible vs approved views, estimated (gross/net) vs confirmed earnings, actual CPM, remaining budget.
- **Activity**: to-do list (overdue/approaching submissions first) and in-app notifications. Works offline — deadlines don't depend on Buffer.

## Prerequisites

```bash
brew install yt-dlp ffmpeg
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Run

```bash
source .venv/bin/activate
python run.py
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The server only listens on `127.0.0.1`; there is no authentication, so do not expose it to a network.

## Configuration

Enter keys in **Settings** (saved to `config.json`) or copy `.env.example` to `.env`.

Precedence per setting: **Settings UI (config.json) → environment/.env → default**. *Clear* removes a saved value so it falls back to `.env`/default. Keys are never returned to the browser.

| Setting | Notes |
|---|---|
| Analyzer engine | `heuristic` (no key), `groq`, `ollama`, `gemini` |
| Buffer API key | From https://publish.buffer.com/settings/api. Needs permission to post and to upload media (`assets:read`, `assets:write`); keys created before December 3, 2026 can't upload. Clips are uploaded directly to Buffer (max 100 MB each) |
| Auto-delete source | Re-render re-downloads the source when needed |
| `SHORTSFACTORY_DATA_DIR` | Optional data location (default `./data`) |

## The campaign workflow

1. **Campaigns → New campaign.** Add the campaign URL, its approved source videos (mark each `authorized` only when the campaign explicitly allows it), allowed platforms, duration range, required hashtags/text, submission deadline in minutes, CPM, fee % and budget.
2. **Clip.** Pick the campaign and a source URL. A source that is not listed as `authorized` triggers a warning you must explicitly acknowledge; the job then records it as unapproved and every clip carries a compliance warning. Campaign duration limits are enforced; other options stay yours.
3. **Review.** Each clip shows virality vs campaign suitability, sub-scores, AI reasoning and compliance warnings (advisory — the best status is "needs your review"). Edit captions per platform, trim & re-render, then **Approve** or **Reject**.
4. **Publish.** Pick Buffer channels; each gets its platform's caption and required metadata (YouTube title/category, Instagram Reel). The post becomes *queued/scheduled* — not published.
5. **Confirm live.** When the post is live, use **Check Buffer** (marks it published only if Buffer reports it as sent) or **Confirm published** with the public URL and actual time. Posts made outside Buffer can be added under **Submissions → Track a manual post**.
6. **Submit.** The submission task appears with a countdown (`deadline = actual publication time + campaign deadline`). Submit on ContentRewards, then **Mark submitted**; later record **Approved/Rejected**.
7. **Earnings.** Enter views (total / eligible / approved) and confirmed earnings per submission; the **Earnings** tab shows estimates and confirmed amounts side by side.

Clip status lifecycle: `generated → in_review → approved → scheduled → published → submission_required → submitted → verified` (plus `rejected`, `failed`).

## Data & compatibility

- Jobs stay in `data/jobs/*.json` (older jobs open unchanged; new fields get defaults). Writes are locked and atomic.
- Campaigns, publications, submissions, metric snapshots and notifications live in `data/shortsfactory.db` (SQLite, versioned migrations; upgrading never drops data).
- Rendered clips/thumbnails stay in `data/clips/<job_id>/`.
- Campaigns are archived, never deleted, so history stays intact.
- A job interrupted by a restart is marked failed and can be **retried**; finished steps (metadata, analysis, rendered clips) are reused.

## API overview

| Area | Endpoints |
|---|---|
| Campaigns | `GET/POST /api/campaigns`, `GET/PUT/DELETE /api/campaigns/{id}` (DELETE archives), `GET /api/campaigns/{id}/check-source?url=` |
| Jobs | `GET/POST /api/jobs` (`campaign_id`, `acknowledge_source_warning` optional), `GET /api/jobs/{id}`, `POST /api/jobs/{id}/retry` |
| Clip review | `PUT /api/jobs/{id}/clips/{i}`, `POST …/approve`, `…/reject`, `…/rerender`, `…/regenerate-captions` |
| Publishing | `POST /api/jobs/{id}/clips/{i}/publish`, `GET /api/publishing`, `GET /api/publishing/{id}`, `POST /api/publishing/{id}/refresh`, `…/confirm-published`, `…/mark-failed` |
| Submissions | `GET/POST /api/submissions`, `GET/PUT /api/submissions/{id}`, `POST …/mark-submitted`, `…/mark-approved`, `…/mark-rejected` |
| Analytics | `GET /api/analytics/overview`, `GET /api/analytics/campaigns/{id}`, `POST /api/analytics/records` |
| Activity | `GET /api/notifications`, `POST /api/notifications/read`, `POST /api/notifications/{id}/read`, `GET /api/tasks` |

Errors return `{"detail": "..."}`; actions needing explicit confirmation return `409` with `confirmation_required`.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

Tests use a temporary data directory and config file; Buffer is mocked.
