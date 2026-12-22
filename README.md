# ☀️ Morning News

A local morning digest of Telegram channels, filtered by a local AI model (LM Studio).
Runs in Docker on macOS, Windows and Linux. The UI is available in English and Russian.

- collects posts from the last successful fetch up to now, so no news is lost however often you press the button (the first time and for new channels it starts at 00:00 yesterday; a cancelled or failed digest doesn't move the mark);
- duplicates are combined: the same news posted by several channels (reworded, translated between Ukrainian and Russian, with other emojis and signatures, or forwarded) becomes one item. The AI writes a short structured text with the facts of all copies; the **Sources (N)** button under it opens the original posts. If the AI is unavailable, the fullest copy is shown;
- the AI checks every post against your rules: show or hide; or choose a [filter system that learns](#news-filter-systems)
  from a single **Not interesting** button;
- real-time progress: collected / processed / shown / hidden, elapsed / remaining / total;
- the feed goes from oldest to newest: images, text, channel, time, link to the post;
- rules are written in plain words, exceptions included (“don't show water outages except in my district”).
- **macOS: news are ready by the time you're at the Mac.** An optional agent collects news, outages and talks on its own as soon as you unlock the Mac in the morning, see [Morning run on unlock](#morning-run-on-unlock-macos).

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

On a Mac this can happen by itself: see [Morning run on unlock](#morning-run-on-unlock-macos).

To stop:

```bash
docker compose down
```

After changing the code, rebuild the container: the app and static files are baked into the image.

```bash
docker compose up -d --build
```

## Morning run on unlock (macOS)

In the morning, as soon as you open and unlock the Mac, the chosen steps run one after another, each after the previous
one is finished: Feed **Get news**, the Digest of a period (yesterday, from yesterday to now, the last 3/7/30 days, this or last week), Outages
**Analyze**, Talks **Build** and Watch **Find out**. Which ones run and the digest's period are set in **Settings → Morning run**
(by default all but the digest and Watch). The Mac doesn't lock or go to sleep while it runs
(closing the lid still puts it to sleep).

How to turn it on:

1. Install Xcode Command Line Tools, if you don't have them yet (the agent is built from source on your Mac):

   ```bash
   xcode-select --install
   ```

2. Install the agent (once; it starts by itself at every login):

   ```bash
   ./mac/install.sh
   ```

3. Open http://localhost:8765 → **Settings → Morning run**, turn on **Run on unlock of the Mac** and set the time
   (07:00 by default). The line “Mac agent is online” shows the agent is working.

The first unlock after that time starts the run, once a day; if the Mac is already unlocked at that time, the run starts
within 5 minutes. **Run now** starts it at once. Docker and LM Studio must be running.

- The agent (`mac/MorningAgent.swift`, a LaunchAgent started at login) only calls the site: `POST /api/morning/run` on
  unlock, on wake and every 5 minutes while unlocked. The site decides whether to run. Right after wake, while Telegram or
  LM Studio is not back yet, the agent tries again every 30 s.
- While the run goes on, the agent holds “no display sleep / no idle sleep”; after it ends the Mac sleeps and locks as usual.
- A step with nothing set up (no channels, no outage channels, no chats, nothing to watch) is skipped; a failed step doesn't stop the next ones.
- The AI answers in the UI language that was on when the settings were saved.
- Agent log: `~/Library/Logs/morning-news-agent.log`. To remove it: `./mac/uninstall.sh`.

### Progress file

While it runs, `data/morning_progress.json` is rewritten every second (atomically), for other apps to show a progress bar:

| Field | Meaning |
|---|---|
| `status` | `idle`, `running`, `done`, `failed` (finished, but some step failed) |
| `started_at`, `finished_at`, `updated_at` | local time, ISO 8601 |
| `elapsed_sec` | seconds since the start |
| `percent` | the whole run, 0–100 |
| `step`, `step_number`, `steps_total`, `phase` | the running step: `digest` (the feed), `weekly` (the digest of a period), `outages`, `chats`, `watch`; only the chosen ones |
| `total`, `processed` | units of the running step: news to filter (while reading Telegram: channels), digest parts or chat parts for the AI, watched things |
| `speed_per_min`, `eta_sec` | of the running step, within its current phase |
| `news` | `collected`, `duplicates`, `shown` (in the feed), `hidden` |
| `steps` | every step: `name`, `status` (`pending`, `running`, `done`, `failed`, `skipped`), counters, times, `error`, `note` (a done step that found nothing new) |

When `PROGRESS_WEBHOOK_URL` is set in `.env`, the service POSTs `{"event": "started", "started_at": "…"}` to it as the run starts,
so the app need not poll the file all day. For the Uvula menu-bar app set it to
`http://host.docker.internal:47813/morning-news/started`. A failed call is only logged.

## News filter systems

**Settings → News filter** switches between four independent systems. Try one for a week, then compare the share of
uninteresting news each of them showed (in all and by day) and how many news it hid by mistake.

| System | How it decides | Needs |
|---|---|---|
| **1.0 Rules** | The AI checks every news against “My rules”, see [below](#dont-show-similar). Doesn't learn by itself | the LLM |
| **2.0 Similarity** | Nearest examples: a news is as interesting as the marked news closest to it in meaning | the embedding model |
| **3.0 Trained model** | Bayesian logistic regression over the meaning and the channel, trained on the marks before every digest | the embedding model |
| **4.0 AI editor** | The LLM keeps a memo of your taste, rewrites it after new marks and rates every news 0–100 by it | the LLM |

In 2.0–4.0:

- A card has **Not interesting** (one click, the card folds into a line with “Undo”) and an optional 👍 **More like this**.
  No rule to write. “Wrongly hidden”, opening a post, its sources or a summary count as interest; a news just scrolled past
  is a weak “fine”.
- Nothing is cut off by topic: every news gets a score, and the best ones are shown within **News a day** (35 by default,
  proportionally less for a shorter period). More channels don't make the feed longer. The rest is in **Hidden**, best first.
- About a tenth of the feed goes to news the system is unsure about (the “testing your taste” badge), so it keeps learning.
- Each system learns only from the marks made in the feeds it built. Before the first marks all of them start from the
  “About me” questionnaire. **Start learning over** deletes the marks of one system; “Reset news” keeps them.
- After switching, press **Filter again** to rebuild the current feed (news already read or marked stay), or wait for the
  next “Get news”.
- If LM Studio is unavailable, the digest fails and the channel marks don't move: no news is lost.

2.0 and 3.0 need an embedding model that understands the languages of your channels (`EMBEDDING_MODEL`,
`text-embedding-bge-m3` by default, 635 MB); the one bundled with LM Studio (nomic) can't tell Russian texts apart:

```bash
lms get "https://huggingface.co/gpustack/bge-m3-GGUF@q8_0" --gguf
```

The math is in `app/ranking.py`, marks and scoring in `app/taste.py`.

## “Don't show similar”

This is how system 1.0 works; the rules have no effect in the other systems.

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
`RULE_FALSE_HIDES_WARN` (1) such cases a window with the rule opens right away: edit, keep or delete it. **Settings → My rules** shows
statistics (hidden / wrongly hidden) and “Disable / Delete” buttons; editing the text resets the “wrongly hidden” counter.

How duplicates are found (`app/dedup.py`), before the rules are applied:

1. Forwards of the same original message are duplicates.
2. Texts are normalized: links, mentions, emojis and punctuation are dropped, Ukrainian/Russian letters are folded,
   words are cut to short stems, and each channel's recurring signature/footer words are ignored.
3. Posts from different channels are duplicates when most of the shorter one is found in the longer one
   (word pairs or words). A much longer post (a roundup) is never a duplicate of a short one.
4. Borderline pairs posted within 12 hours that share names, numbers and key words (rewritten or translated news)
   are confirmed by the AI (same event, even if one post has more details). If LM Studio is unavailable, they are kept as separate posts.
5. A group of copies is combined by the AI into one text: every fact of every copy, both versions where the sources
   disagree. Filter rules check the combined text.

Posts of one channel are never merged unless their text is identical.

**Reset news** (next to “Get news”) deletes all collected digests and images and resets the channel marks,
so the next digest is collected again since yesterday. Channels, rules, the marks the filter systems learned from
and the Telegram login are kept.

## News archive

Every post fetched by **Get news** (hidden ones and duplicates included) is also saved to `data/news_archive.db`
for future trend analysis and forecasts.

- text and metadata only: channel, time, edit time, views, forwards, forward origin; no images or media;
- no duplicates: a post is identified by its channel and message id, fetching it again only refreshes text and counters;
  copies of the same news from other channels are linked to the kept post (`dup_of`);
- compact: plain text is raw-deflated (about half the size), times are unix seconds;
- append-only: a trigger forbids deleting news and sources, **Reset news** doesn't touch the archive;
- groundwork for analysis: `news_facets` (sphere, topics, sentiment per news, filled by the AI later),
  `trend_reports` (saved reports), `app/archive.py` (`news`, `iter_texts`, `stats`);
- read-only API: `GET /api/archive/stats`, `GET /api/archive/news` (`since`, `until`, `source_id`, `q`, `unique`).

In SQL, `news_text(text_z)` gives the text back.

## Outages

The **Outages** tab shows whether there is power and water at your address now and when to expect them back.

- **Settings** (sub-tab): power channels and water channels (one or several each), and the power outage group.
  The address is taken from **Settings → My rules → About me**.
- **Analyze** reads the channels' news for the last `OUTAGE_LOOKBACK_HOURS` (24), keeps only posts about power / water
  and gives them to the AI with your address. The AI works out the city and district, the outage group
  (from the channels' lists of addresses by group, or the one you entered) and the outages that concern
  your house, street, group, district or the whole city.
- Group schedules (“Група 3.1 / 06:00 — 10:30; …”) are read from the posts by the app itself, so the times are exact.
  If the channels publish schedules of several companies with the same group numbers, enter the group with the company
  (`DTEK 3.1`). The group can be looked up by address on the power company's website.
- Messages without addresses or groups (“consumers de-energized since 06:00, power back by 11:30”) concern you only if
  your group's schedule has an outage at that time (±30 minutes): then they count as your group's outage, otherwise they are dropped.
- A yellow warning sign on the tab means there is no power or water right now.
- The state (on / off, back at …, next outage) is recalculated from the outages found every time the page is opened,
  so it stays right as time goes by. An outage with no known end counts as going on for 12 hours.

`OUTAGE_MAX_CHARS` (9000) and `OUTAGE_POST_CHARS` (1800) limit how much text goes to the AI; it is halved if it doesn't fit
into the model context.

## Talks

The **Talks** tab tells what people talk about in group chats (gossip, rumours, advice, complaints) — chats where
people just talk, not news channels. They never reach the feed, the rules or the archive.

- **Chats** (sub-tab): add group chats by @username / link or pick them from your chats (supergroups and old basic groups).
- **Collect** reads the chats since the last report (`CHAT_DEFAULT_HOURS`, 24, the first time) or for the chosen hours,
  at most `CHAT_MAX_HOURS` (168) and the newest `CHAT_MAX_MESSAGES` (2000) messages per chat.
- Short messages (under `CHAT_MIN_CHARS`, 12) and bots never reach the AI. Participants are anonymous for the AI (“P3”).
- Map: each piece of a chat (`CHAT_PART_CHARS`, 10000; forum topics apart) gives its topics and their messages.
  How hot a topic is — messages, participants, reactions — is counted from the messages: the AI's ones plus every answer to them.
- Reduce: the `CHAT_REDUCE_TOPICS` (60) hottest topics of all chats are combined, ranked by importance (and your
  “About me” answers) and marked new / still talked about against the previous report. Each topic links to its key message.
- The last `KEEP_CHAT_REPORTS` (30) reports are kept and can be opened again.

## Watch

The **Watch** tab follows things you wait for: “season 3 of The Sopranos”, “can I buy the Telepath clip”.

- **Find out** checks every item (the round arrow on a card checks only that one): the AI makes 2–3 search queries, the web is searched, and the
  AI answers from the results: *yes*, *announced*, *not yet* or *unclear*, with the date and links. A status that differs
  from the previous check is marked.
- **Find out** searches for an item once a day (local time, `TZ`): pressed again the same day it skips what has been checked.
  If Tavily failed, the item is tried again.
- The red number on the tab is how many things have happened since you last opened it (on **Feed**: unread news).
- What has already happened (status *yes* with links) is skipped by **Find out**, so it doesn't use up the search limit;
  the round arrow still checks it.
- Google News is always searched: it needs no key but gives headlines only. For the rest of the web (shops, official sites)
  put a key from [Tavily](https://app.tavily.com) into `TAVILY_API_KEY` in `.env`: 1000 free searches a month, one check of an
  item takes 2–3. When Tavily fails or its limit is used up, the answer comes from Google News and the card says so.
- `WATCH_MAX_RESULTS` (20): results given to the AI per item. Only the search queries leave the computer.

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
- the last `KEEP_DIGESTS` digests are kept;
- `TG_CONCURRENCY`: how many channels are read and media files downloaded at once (default 4).
- `TG_TIMEOUT`: seconds one Telegram request may go unanswered before it fails (default 90).

## LM Studio

- Docker Desktop (macOS/Windows): the default address `http://host.docker.internal:1234/v1` works out of the box.
- Linux: enable **Serve on Local Network** in LM Studio, otherwise the container can't reach the server.
- `LLM_CONCURRENCY`: how many posts to check in parallel (set it equal to “Parallel” in LM Studio).
- Without filter rules the AI isn't called at all, and every post is shown.

## Stack

Python 3.12 · FastAPI · Telethon · SQLite · vanilla JS · Lucide icons.
API docs: http://localhost:8765/docs
