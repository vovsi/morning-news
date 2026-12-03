# ☀️ Morning News

A local morning digest of Telegram channels, filtered by a local AI model (LM Studio).
Runs in Docker on macOS, Windows and Linux. The UI is available in English and Russian.

- collects posts from the last successful fetch up to now, so no news is lost however often you press the button (the first time and for new channels it starts at 00:00 yesterday; a cancelled or failed digest doesn't move the mark);
- the AI checks every post against your rules: show or hide;
- real-time progress: collected / processed / shown / hidden, elapsed / remaining / total;
- the feed goes from oldest to newest: images, text, channel, time, link to the post;
- rules are written in plain words, exceptions included (“don't show water outages except in my district”).

## Requirements

- [Docker Desktop](https://www.docker.com/products/docker-desktop/) (or Docker Engine + Compose on Linux);
- [LM Studio](https://lmstudio.ai/) with a loaded model and a running server (Developer → Start Server, port 1234);
- Telegram `api_id` and `api_hash`: https://my.telegram.org/apps.

## First run

```bash
cp .env.example .env
```

Fill in `.env`: `TG_API_ID`, `TG_API_HASH`, `TG_PHONE` (optionally `TG_PASSWORD` for 2FA).

```bash
docker compose up -d --build
```

Open http://localhost:8765 → **Settings**:

1. **Telegram**: press “Get code” and enter the code from Telegram (and the 2FA password, if you have one).
2. **Channels**: add them by `@username` or link, or pick from your subscriptions.
3. **My rules**: describe what you don't want to see; the AI turns it into a rule (you can edit it). The **About me** block (address, district, work) is there too: anything that concerns you personally is never hidden by rules.
4. **AI model**: check the LM Studio connection and choose a model.
5. **Interface**: switch the language (English by default). New AI rules are written in the chosen language.

## Every morning

```bash
docker compose up -d
```

http://localhost:8765 → **Get news**.

To stop:

```bash
docker compose down
```

After changing the code, rebuild the container: the app and static files are baked into the image.

```bash
docker compose up -d --build
```

## “Don't show similar”

- Every news card has a **Don't show similar** button → “This topic / This source / This type of news”.
- The AI suggests a short rule (“Don't show: incidents (fires, car crashes) outside my district”); you can edit, save or cancel it.
- Once saved, the post leaves the feed right away and a **“Hidden by the rule. Undo”** notice appears; undo deletes the rule and brings the post back.
- The new rule applies to this post immediately and to the others on the next “Get news”.

How the filter works: active rules (with their ids) and the “About me” text go into the evaluation prompt. The AI returns
`matched_rule_ids` and `personal_relevance` (0–10). A post is hidden when a rule matched and
`personal_relevance < PERSONAL_RELEVANCE_THRESHOLD` (7 by default). If the AI fails or returns a malformed answer,
the post is shown unfiltered and the error is logged.

Hidden posts are not deleted: at the bottom of the feed there's a collapsed **Hidden: N** block with the reason (the rule text)
and a **Wrongly hidden** button, which brings the post back and increments the rule's error counter. After
`RULE_FALSE_HIDES_WARN` (2) such cases the app suggests editing or disabling the rule. **Settings → My rules** shows
statistics (hidden / wrongly hidden) and “Disable / Delete” buttons; editing the text resets the “wrongly hidden” counter.

**Reset news** (next to “Get news”) deletes all collected digests and images and resets the channel marks,
so the next digest is collected again since yesterday. Channels, rules and the Telegram login are kept.

## Language

The UI language is stored in the browser (`localStorage`) and sent with every API request in the `X-Lang` header (`en` or `ru`).
The server uses it for error messages and for the language the AI writes rules in. Translations:
`static/i18n.js` (UI) and `app/i18n.py` (server).

## Tests

```bash
docker run --rm -v "$PWD":/src -w /src morning-news:latest sh -c "pip install -q -r requirements-dev.txt && python -m pytest -q"
```

## Data and secrets

- all keys and logins live only in `.env` (not tracked by git);
- the SQLite database, the Telegram session and images are in `data/` (not tracked by git);
- the site listens on `127.0.0.1` only, so it isn't reachable from outside;
- the last `KEEP_DIGESTS` digests are kept.

## LM Studio

- Docker Desktop (macOS/Windows): the default address `http://host.docker.internal:1234/v1` works out of the box.
- Linux: enable **Serve on Local Network** in LM Studio, otherwise the container can't reach the server.
- `LLM_CONCURRENCY`: how many posts to check in parallel (set it equal to “Parallel” in LM Studio).
- Without filter rules the AI isn't called at all, and every post is shown.

## Stack

Python 3.12 · FastAPI · Telethon · SQLite · vanilla JS · Lucide icons.
API docs: http://localhost:8765/docs
