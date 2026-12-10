# UltraDash

Training-load analytics for ultrarunners. I run ultras, and generic fitness apps don't answer the questions I actually ask: am I stacking back-to-back long runs? Is my workload spiking? Am I really tapering? Am I fading late in a race, and does the night make it worse? So I built the tool.

Live at https://tsukiyo.app as Tsukiyo (月夜, moonlit night).

## Stack

Python 3.11, FastAPI, SQLite (stdlib `sqlite3`, no ORM), Jinja2, Chart.js, gpxpy, fitparse, pytest.

## Architecture

browser → FastAPI (app/main.py) → metrics engine (app/metrics.py) → SQLite
                                     ↑
                        pure functions, fully tested

Runs sync from COROS through the COROS MCP (OAuth 2.0 + PKCE). Uploads are parsed first (GPX with gpxpy, FIT with fitparse), then stored.

## Features

- **COROS auto-sync** — connect once, runs import automatically. FIT import, re-checks the last 7 days on every sync.
- **GPX + FIT upload** — drag in a file from any watch or app.
- **NGP + rTSS** — grade-adjusted pace and run stress, so hilly runs score fairly against flat ones.
- **PMC** — fitness (CTL, 42-day), fatigue (ATL, 7-day), and form (TSB) from daily training stress.
- **Fade + night fade** — how much you slow down in the second half of a long race. Fade % = (second-half NGP − first-half NGP) / first-half NGP × 100, halves are Q1+Q2 vs Q3+Q4, gated at 50K or 6 hours. Night fade only when the late miles actually fell at night (10pm–5am). Always shown with rTSS.
- **Race plan** — goal pace, threshold pace, and per-loop fuel targets (75g carbs / 450mg sodium / 22oz fluid per hour) for any race distance.
- **AI run feedback** — on-demand coaching notes via OpenAI (gpt-5.4-mini) on summarized run metrics only, ~$0.001 per call. Raw GPS never leaves the server.
- **Share cards** — clean share sheet (Save, Copy Link, Instagram Stories, Snapchat) with real race data on the card.
- **Sleep + HRV** — 7-night sleep and HRV trends from COROS.
- **Weekly load** — km and time-on-feet per ISO week.
- **7-day rolling km** — trailing workload trend.
- **Spike flags** — weeks jumping >30% over the previous week.
- **Back-to-back detection** — pairs of 25+ km runs on consecutive days (configurable threshold).
- **Taper score** — 3-week pre-race volume vs. the 3 weeks before that.
- **Accounts** — Google sign-in, COROS connect, Garmin connect (OAuth 2.0, in progress). Tokens encrypted at rest, logins rate-limited, push notifications.

## Run it locally

```bash
python -m venv venv
venv\Scripts\python.exe -m pip install -r requirements.txt
venv\Scripts\python.exe -m uvicorn app.main:app --reload