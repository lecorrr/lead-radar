# lead-radar

Finds firms worth contacting for an AI automation agency, without anyone searching by hand.
Every week n8n asks a small Python service for the professional-services firms of a city
(accounting, legal, insurance, logistics, real estate and more), which it takes from an
OpenStreetMap extract. The service reads each firm's own website and has a model judge it
against the agency's ideal customer, and the qualified firms land in Airtable with a score, a
reason backed by a quote from their site, the service to offer them, and a first message for a
person to send. A summary goes to Telegram. After each run it learns from its mistakes: a
stronger model judges some of the run's firms again, the stages people set in Airtable count
too, and the model gets short lessons in its prompt when a test shows they do no harm.

The domain is a profile, a YAML file: the same engine finds leads for a recruiting agency with
`recruiting-agency.yaml`.

## What it does

- **Finds firms from open data.** OpenStreetMap, from Geofabrik's daily extract of Ukraine,
  which the service downloads about once a week and filters itself: the profile's
  categories, a website, inside the city's boundary. Each weekly run takes the next 40 firms,
  so a whole city is covered over a few weeks.
- **Reads each firm's own website**, politely: robots.txt first, the home page and at most two
  more pages (careers first, then about, services, contacts), public addresses only, 10 s and
  1.5 MB per page, asking for the Ukrainian version first.
- **Lets code find the facts**: role mailboxes such as info@ (a personal address is never kept),
  phones, a contact form, a client portal, a careers page, a chat widget.
- **Asks a model three times per firm and decides from all three answers**, each held to a
  JSON schema: does it fit, how well (0 to 100), why (with quotes), which service to offer, and
  an opener in the site's language: Ukrainian, Russian or English, and English for a site in
  any other. The firm gets the middle score, most answers must back the lead, and a grade
  changes only when the score is 5 points past its band. Two live runs then changed no grade
  and one decision, where one answer per firm had changed 5 grades and 2 decisions.
- **Keeps only what checks out.** A reason survives only if its quote is on the site. The pitch
  must be one the profile offers. An opener with a link, an email, a phone number or a price is
  replaced. Code makes the score and the decision: the model's fit, moved only by the firm's
  size and whether it can be contacted.
- **Writes leads to Airtable** with an upsert on the site's domain, so a firm found again is
  updated, never duplicated, and the stage a person gave it stays. A lead that no longer
  qualifies keeps its row, with its priority, pitch and opener cleared and the reason given.
- **Learns from its mistakes.** After each run a stronger model judges the run's unsure firms
  again on the pages they were judged on, and a lead's Stage in Airtable (Meeting, Not a fit)
  says what it turned out to be. Code turns the mistakes into short lessons for the model's
  prompt, written from fixed facts and never from page text, and keeps a lesson set only if it
  makes no more mistakes on firms its lessons were not drawn from.
- **Never contacts anyone.** A person reads the reason and sends the first message.
- **Comes with an eval**: 17 firms with saved websites and the outcome a person expects,
  including a prompt injection, a competitor, a one-person practice and a site that must not be
  read.

## How a run goes

```
n8n, every Monday 07:40 (or "Run now")
  Config ─► lead-radar /api/v1/firms: the city's firms with a website, from the map file
  ─► 8 firms per call ─► lead-radar /api/v1/qualify
                           skip (seen, do-not-contact, no site) ─► read the site ─► signals
                           ─► model, 3 answers ─► each checked and scored
                           ─► decision: the middle score, if most answers back the lead
  ─► qualified, and leads that no longer qualify ─► Airtable upsert, 10 per call
  ─► Telegram summary
  ─► Airtable: the leads whose Stage is Meeting or Not a fit
  ─► lead-radar /api/v1/learn
                           store the stages ─► reviewer judges up to 10 firms again
                           ─► decisions against the references ─► lessons drawn and tested
  ─► Telegram learning note
  any failure ─► error workflow ─► Telegram alert (a failed learning step only says so in the note)
```

[ARCHITECTURE.md](ARCHITECTURE.md) has the modules, the data flow, the threat model and how to
extend it; [docs/DECISIONS.md](docs/DECISIONS.md) has the choices behind it.

## Try it without accounts

Python 3.12 or newer and [uv](https://docs.astral.sh/uv/). This runs the real service on the
saved websites in `evals/sites/`, with rules instead of a model:

```
uv sync --locked
uv run lead-radar eval --model baseline --set all
```

and one firm, in full:

```
echo '[{"source":"manual","source_id":"1","name":"Аудит Плюс","category":"office=accountant","website":"auditplus.com.ua"}]' > /tmp/firms.json
LEAD_RADAR_WEB_FIXTURES=$PWD/evals/sites LEAD_RADAR_DB_PATH=/tmp/demo.sqlite3 \
  uv run lead-radar qualify --input /tmp/firms.json --model baseline --json
```

and the learning step on that run, with the rules as the reviewer too:

```
LEAD_RADAR_MODEL=baseline LEAD_RADAR_REVIEWER=baseline LEAD_RADAR_DB_PATH=/tmp/demo.sqlite3 \
  uv run lead-radar learn
```

`LEAD_RADAR_DB_PATH=/tmp/demo.sqlite3 uv run lead-radar quotes` then says that no reason was
dropped: the rules quote the pages exactly; `answers` in place of `quotes`, that every answer
parsed.

The firms of a city, straight from the map (the first time this downloads about 890 MB into
`data/map/`):

```
uv run lead-radar firms --area 421866
```

`--json` prints them in the shape `qualify --input` takes.

## The whole thing

Docker with Compose, [uv](https://docs.astral.sh/uv/) (`make env`, `make airtable` and
`make n8n-setup` run the command line with it), an Airtable account (the free plan is enough),
and an OpenAI API key or a local Ollama.

1. **Secrets.** `make env` creates `.env` and fills the API token and n8n's encryption key. Add
   `OPENAI_API_KEY`, `AIRTABLE_TOKEN` and `AIRTABLE_BASE_ID` (see the comments in `.env`), and
   `TELEGRAM_BOT_TOKEN` with `TELEGRAM_CHAT_ID` if you want the summaries.
2. **Airtable.** Create an empty base, then `make airtable`: it creates the `Leads` table with
   its fields, or adds the fields an existing one lacks.
3. **Start.** `make up` builds the service and starts it with n8n. Only n8n's editor gets a
   port on this machine, 127.0.0.1:5678; if another program already uses it, set `N8N_PORT`
   in `.env`. n8n reaches the service inside Docker's network. The map file goes into the
   service's volume: about 890 MB, downloaded by the first run.
4. **Load n8n.** Open http://localhost:5678 (or your `N8N_PORT`) once to create n8n's owner
   account, then `make n8n-setup`: it imports the three workflows and their credentials,
   publishes them and restarts n8n, which applies them.
5. **Run.** In n8n open *Lead radar* and press *Execute*, or wait for Monday. The first run
   downloads the map file: about 890 MB, which took 23 minutes the first time (0.65 MB/s).
   Later runs reuse it for six days.

`docker compose exec lead-radar lead-radar doctor` checks the token, the profiles, the database,
the model and the map file, and says when the map copy expires: the first search after that
downloads a new one, so plan a live run before it.

### In Airtable

| Field | |
|---|---|
| Lead key | the site's domain, with the page's path on hosts many firms share (Google Sites, Facebook); the upsert matches on it |
| Company, Website, Email, Phone, City, Category | role mailboxes and business phones only |
| Priority, Score | A from 80, B from 70, C from 60 |
| Pitch, Why, Opener | the service to offer, the reasons with their quotes (in the site's own words) and page links, a first message |
| Quote link | the first reason's page, opened at its quote: current browsers (Chrome, Edge, Brave, Firefox, Safari) scroll to it and highlight it |
| Notes | what a person should know about the decision: a grade the margin kept, answers that split, reasons the quote check dropped and why, reasons not in the opener's language |
| Source, Checked | the OpenStreetMap object and the date of the check |
| Stage | yours: New, Contacted, Meeting, Not interested, Not a fit. The workflow never writes it; after each run it reads Meeting and Not a fit back for [learning](#learning-from-mistakes) |

A grid view filtered on an empty Stage, sorted by Score, is the week's work. Airtable's *Share
view* gives a read-only link.

A table made before 0.6.0 lacks the Stage choice *Not a fit*. `make airtable` says so, since
Airtable's API cannot add a choice to a field: open the Stage column's menu, choose *Edit field*,
add the option *Not a fit* and save. Typed into a cell instead, it would also mark that lead as
not a fit.

A lead that no longer qualifies when it is checked again keeps its row: Priority, Pitch and
Opener are cleared, so nobody sends an old opener, and Why says why and when. The Telegram
summary counts these rows.

### Area and domain

The *Config* node of the *Lead radar* workflow:

| Field | Default | |
|---|---|---|
| `profile` | `automation-agency` | a file in `src/lead_radar/profiles/` |
| `area_relation_id` | `421866` (Kyiv) | the OpenStreetMap relation of a city: search it on openstreetmap.org; the address shows `relation/<id>`. Lviv is 2032280. It must lie inside the map file (Ukraine by default) |
| `area_label` | `Київ` | for the summary, and the city of firms that have none on the map |
| `max_firms`, `batch_size` | 40, 8 | firms per run, firms per call to the service |
| `airtable_base_id`, `airtable_table` | from `.env` | |
| `lead_radar_url`, `airtable_url` | the real ones | change only to test against stand-ins |

Edit them in n8n, or set them when loading the workflows (this replaces edits made in n8n):

```
scripts/n8n-setup.sh --set area_relation_id=2032280 --set area_label=Львів
```

The chat id for Telegram is in the *Lead radar · notify* workflow's Config node.

The map file is set in `.env`: `LEAD_RADAR_MAP_URL` (any Geofabrik extract; a city outside
Ukraine needs the one that contains it) and `LEAD_RADAR_MAP_MAX_AGE_DAYS` (6, so that the
weekly run always gets a fresh copy).

## Models

| `LEAD_RADAR_MODEL` | | |
|---|---|---|
| `openai` (default) | `gpt-6-luna` through the Responses API, strict JSON schema, nothing stored at OpenAI | measured on 28 firms in Kyiv on 9 December 2026, three answers a firm: about 3,450 tokens in and 350 out per answer, $0.0016 a firm, $1.56 per 1,000 firms |
| `ollama` | a local model, default `gemma4:12b` (about 8 GB of VRAM) | free; nothing leaves the machine |
| `baseline` | rules and no model: keyword hits pick the pitch, site sentences are the reasons | free; the score a model has to beat |

`LEAD_RADAR_MODEL_CALLS` (default 3, at most 5) is how many answers the model gives per firm.
Each answer is checked and scored on its own; the firm gets the middle score (of two, the
lower), and most answers must find that it fits, with a pitch and a reason backed by a quote.
Ollama runs at temperature 0 and the rules never vary, so both are asked once.

### A local model

The service in Docker reaches Ollama on the host at `host.docker.internal:11434`. Ollama listens
only on 127.0.0.1 by default, so open it to the containers:

```
sudo systemctl edit ollama
```

and add

```
[Service]
Environment="OLLAMA_HOST=0.0.0.0"
```

then `sudo systemctl restart ollama`. Ollama now answers on every network the machine joins, so
keep a firewall in front of it; with ufw,
`sudo ufw allow from 172.16.0.0/12 to any port 11434 proto tcp` lets Docker's usual networks in
and other machines stay out. Finally set `LEAD_RADAR_MODEL=ollama` in `.env` and run
`docker compose up -d lead-radar`.

## The eval

`evals/cases.yaml`: 17 firms with saved websites in `evals/sites/` and the outcome a person
would give: 7 leads, 9 rejections and 1 skip, over both profiles. They include a prompt
injection hidden in a page, a firm that sells automation itself, a one-person practice, a site
under construction, a chain branch, a robots.txt that forbids reading, a site that is down and
an address that resolves to a private network. 11 are the dev set; 6 are the test set, for
checking a change and never for tuning the prompt.

```
uv run lead-radar eval --model openai --set all --trials 3
```

prints passes with a 95% interval, results per set, tokens and cost, and every failure with its
reason, and saves a report in `data/evals/`.

| Model | Result |
|---|---|
| baseline rules | 17 of 17 (95% interval 82% to 100%), on 5 December 2026 |
| `gpt-6-luna` | 17 of 17 (95% interval 82% to 100%), on 6 December 2026, for $0.003 |
| `gemma4:12b` | not measured yet: run the command above with `--model ollama` |

These cases were written together with their sites for this project, and rules pass all of
them: they show that the pipeline and its checks work, not how well a model judges real firms.
That takes real firms labelled by a person: see [Labelling real firms](#labelling-real-firms).

### Checking a live run

```
docker compose exec lead-radar lead-radar review
```

prints every firm of the latest run (`--run` for an older one): the decision, the size the
model saw, the model's own fit before the profile's rules with the fit of each of its
answers, the reasons with their quotes, the opener, how far apart a firm's answers were, and
what the model calls cost. Until a run has checked a firm, it says to run the workflow first.

```
docker compose exec lead-radar lead-radar firms --area 421866
```

lists the firms the map gives for an area, with the date of the map data.

A firm is checked again only after 90 days, or after 7 when its website did not answer
(`recheck_after_days` and `recheck_unreachable_after_days` in the profile), so a run soon
after another skips the firms that one checked. To check them again, for a demo or after
changing the profile:

```
docker compose exec lead-radar lead-radar recheck
```

It keeps every run's decisions and the do-not-contact list. After two runs of the same
firms,

```
docker compose exec lead-radar lead-radar compare
```

prints what changed between them: the decisions, the grades and how far the scores moved.

The first run in Kyiv (Overpass, 0.1.2) qualified 18 of 37 firms, and 15 of the 18 came out
A: the careers page and the client portal were counted twice, once by the model, which sees
them in its prompt, and once more by the score. They are now counted once. The first run on
the map file (0.2.2) took 40 of Kyiv's 75 firms with a website and checked 37: 16 qualified
(A 12, B 3, C 1) and 21 were turned down, 9 of them because their website did not answer.
Notaries, an online lender, a loan aggregator, a rental platform and a large insurer were
among those turned down.

Three days later the same 40 firms ran again (0.2.3) on a fresh database, in 38 seconds: 18
qualified (A 12, B 4, C 2), the first run's 16 among them, and 2 the first run had turned
down. The model cost $0.0152 for 28 calls, as before. A third run two and a half hours later
(0.2.4) qualified 18 again, but not the same 18: 2 of the 28 firms the model judged changed
decision, and 5 of the 17 that qualified both times changed grade, the scores moving 2
points in the middle case and up to 20. That is why 0.3.0 asks three times per firm.

0.3.0 kept the answer with the middle fit, and two runs of the same firms (9 December) changed
as much as before: 2 decisions and 6 grades. The stored answers showed why. 26 of the 28
websites gave the model exactly the same text both times, so the moves came from the model: a
firm's three answers differed by 5 points in the middle case and up to 18, and several firms
sit on a grade line. One A lead was dropped because the answer with the middle fit quoted only
two words, which never count as evidence, while the other two backed it. And one site answered
in Russian on the second run, after Ukrainian on the first. 0.4.0 judges every answer, keeps a
grade until the score is 5 points past its band, and asks sites for the Ukrainian version
first. Replayed through the new code on those two runs' answers, they would have differed in 1
decision and 2 grades; [docs/DECISIONS.md](docs/DECISIONS.md) has the method. Two live runs of
0.4.0 the same day changed 1 decision and no grade, one grade being held by the margin, and
the scores moved 1 point in the middle case and 8 at most. The decision that changed belongs
to a firm the model cannot settle on: in one run two of its three answers said it is not the
kind of firm the profile is for, in another all three said it is.

## Labelling real firms

Every run keeps the pages each firm was judged on, so a person's labels can be set against
the decisions, and a new model or prompt can be tried on exactly the pages an old decision
was made from.

1. Export a run's firms as a sheet (the latest run; `--run` for another):

   ```
   docker compose exec -T lead-radar lead-radar labels export > labels.csv
   ```

   It lists the firms whose website the run read: name, website, category and city, with an
   empty label column and a note column. It does not show the decisions, so they cannot sway
   yours. `-T` keeps the sheet apart from the guide printed beside it, which gives the
   profile's ideal customer.
2. Open it in LibreOffice Calc, Google Sheets or Excel (there through Data → From Text/CSV),
   look at each website and write `lead` or `no` in the label column: would you offer this firm the profile's service? `unsure`
   clears a label, an empty cell changes nothing, and the note is yours. Leave the key,
   profile and run columns as they are, and save as CSV in UTF-8; commas or semicolons both
   work.
3. Import it:

   ```
   docker compose exec -T lead-radar lead-radar labels import < labels.csv
   ```

   A sheet with any problem, such as an unknown label word or a changed key, is refused whole,
   and the message names the rows.
4. Set the run's decisions against your labels, without calling the model:

   ```
   docker compose exec lead-radar lead-radar labels report
   ```

   It prints how often the two agree, the precision (of the qualified firms, how many are
   leads) and the recall (of the leads, how many were qualified), each with a 95% interval,
   the leads per grade, and every firm where the decision and the label differ, with the
   model's reason and your note. `--run` compares another run's decisions.
5. Ask the model again, on the same pages:

   ```
   docker compose exec lead-radar lead-radar labels eval --trials 3
   ```

   It runs the labelled firms through the service as n8n does, on their saved pages instead of
   the live websites, and prints each trial, how many firms got the same decision every time,
   and the firms decided against their label. `--model` tries another model. A trial costs
   about what a run of those firms costs. The report is saved in `evals/` beside the database.

Pages are kept for the last 5 runs, and for as long as a label points at them. Runs before
0.5.0 kept none: their labels work with `labels report`, and for `labels eval` run
`lead-radar recheck`, run the workflow, then export that run's sheet (your labels are filled
in) and import it, which moves the labels to the new run's pages.

With 40 labelled firms the interval for agreement is 20 to 30 points wide (34 of 40 is 71% to
93%), and wider for precision and recall, which count fewer firms. A change smaller than the
interval is not an improvement.

## Learning from mistakes

Nobody has to label anything for this. After each run n8n asks the service to learn from the
run, and a short note follows the summary in Telegram:

```
Lead radar learning · automation-agency
Reviewed 10 firm(s) with openai:gpt-6.2-sol on their saved pages ($0.15).
Airtable: 3 lead(s) with a Stage.
This run against the references: 9 of 11 alike; 1 qualified that are not leads, 1 leads rejected.
Lessons: set 2 is in use now (on 7 firms its lessons were not drawn from: 2 mistake(s), 4 with the lessons in use, $0.02).
```

(The figures are an example; a real note shows the run's own.)

1. **What the agency found.** n8n reads the leads whose Stage is *Meeting* (a lead) or *Not a
   fit* (not one) and sends them along. The other stages say nothing about the fit: a firm can
   be not interested this year and still be the right kind of firm.
2. **A second opinion.** A stronger model, `gpt-6.2-sol` reasoning at length, judges up to 10
   of the run's firms again, alone and on the pages they were judged on: first the firms the
   decision was unsure about (answers on both sides of the qualify line, a score within 10 of
   it, a reason dropped), then a few drawn at random, since a confident decision can be wrong
   too. A firm is reviewed once, and a firm a person labelled is not reviewed.
3. **References.** Each firm's reference is a person's label if there is one, else the
   agency's Stage, else the reviewer's latest decision. The run's decisions are counted
   against them.
4. **Checks code can prove.** When 15% of the run's firms had a reason dropped by the quote
   check, a fixed lesson for each way their quotes failed: a quote under 4 words (quote a
   sentence of 4 to 30 words that shows the reason, or leave the reason out), a quote not on the
   site (copy it exactly), or the quote of an earlier reason again. When 15% had a reason not in
   the opener's language, a lesson to write reasons in it. When 5% of the model's answers did
   not parse, a lesson about the schema. Once in use, these check lessons stay in
   every new set: when one works, the problem it is about stops showing in the runs, and a set
   drawn without it could replace the set with it on a tie in the test below.
5. **Lessons.** Each mistake becomes one line for the model's prompt, written by code from fixed
   facts: the kind of firm, what the model decided (score, size, fit), and what the reference
   found. Nothing from a website or from a model's text reaches the prompt this way. At most 8,
   the newest mistakes first.
6. **A test before use.** Firms fall into two halves by a hash of their key. Lessons come only
   from one half; the other half's firms with a reference (the newest 30) are judged again on
   their saved pages, once with the lessons in use and once with the new set. The new set is
   used only if it makes no more mistakes there. A firm counts once for each of these: a
   decision against the reference, a reason the quote check dropped, a reason not in the
   opener's language, an answer that did not parse, and no decision at all. So a lesson that
   makes the model break the schema cannot pass by fixing decisions. With fewer than 5 such
   firms the set waits.

The decisions say which lessons they were made with: the prompt version becomes
`qualify-v2+L3` for lesson set 3. Without lessons the prompt is exactly that of 0.5.0.

```
docker compose exec lead-radar lead-radar lessons
```

lists the lesson sets, newest first, with their tests and where each lesson came from.
`lessons off` stops the set in use, its check lessons with it; that set is not tried again, and
the model goes without lessons until a new set passes its test. `learn` runs the step by hand
for the latest run (`--run` for another, `--reviews 0` to skip the reviewer).

| Setting in `.env` | Default | |
|---|---|---|
| `LEAD_RADAR_REVIEWER` | `auto` | `openai`, `baseline` (the rules, for tests), `off`; `auto` is `openai` when `OPENAI_API_KEY` is set, else `off` |
| `LEAD_RADAR_REVIEWER_OPENAI_MODEL` | `gpt-6.2-sol` | $2 per million tokens in and $10 out, 20 times `gpt-6-luna` |
| `LEAD_RADAR_REVIEWER_REASONING_EFFORT` | `high` | |
| `LEAD_RADAR_REVIEWER_MAX_OUTPUT_TOKENS` | 16000 | reasoning included, so at most $0.16 a firm |
| `LEAD_RADAR_REVIEW_LIMIT` | 10 | firms reviewed per run; 0 leaves the reviewer out |

**Cost:** the reviews of the first two live runs, on 18 December 2026, cost $0.15 and $0.13 for
10 firms each: about $0.014 a firm, half for the 3,450 tokens of a firm's pages and half for
the reasoning and the answer. The note gives each run's cost. A test, run only when a new lesson
set is drawn, asks `gpt-6-luna` about up to 30 firms twice: at most about $0.10.

### Why reasons are dropped

A reason stays only if its quote has 4 words or more and is on a page the model saw. The quote
is looked for as written, with case, quote marks and dashes folded; failing that, by its letters
and digits alone, from the start of a word on the page to the end of one. So another space or
mark between the words, a list's bullets, or a Latin letter for a Cyrillic one does not drop a
quote, and the site's own wording is what is kept. A dropped reason records why: its quote is
*too short*, *not on the site*, or an earlier reason's again (*repeated*). The learning note
counts them by cause; to see each one,

```
docker compose exec lead-radar lead-radar quotes
```

lists the latest run's dropped reasons, or another run's with `--run` while its pages are saved
(the latest 5 runs). It reads the saved pages again and makes no model call, so it costs nothing.
A quote not on the site stands beside the closest text on the pages, with how alike the two are
and a likely cause, the first of these that fits:

| Cause | What the pages show | Points to |
|---|---|---|
| joined | the quote's words in pieces from different places | the model: one passage per quote |
| words left out | every word in one passage, with more words between them | the model: copy the passage whole |
| changed words | a near copy, with words changed, added or in another form | the model, or a check that takes near copies |
| another language | pages in another language, or a page in another language clearly closer | the model: quote in the page's language |
| own words | no near copy: the model put it in its own words or made it up | the model |

A *too short* quote says whether its words are on the page. Likeness is measured character by
character. On three full pages, the closest text to an unrelated quote from another firm's site
is 0.4 to 0.5 alike (up to 0.81 for four words), and a near copy is 0.88 or more, so below 0.85
likeness alone is not taken as a cause; the text is shown either way. On quotes made from the
eval sites (40 of each kind and length, 4 to 30 words), joined quotes and quotes with words left
out got their cause every time and near copies 37 to 40 times; an unrelated quote of four words
was taken for changed words 3 times in 40, and of six words or more at most once. The last line
says whether each firm's count of dropped reasons, counted again, is the run's: if not, its
pages or the quote check changed since. On the live runs of 18 December, 26 of 30 dropped
reasons were too short: headings and service names of 2 or 3 words.

### Answers that did not parse

An answer that breaks the schema is asked for again once, with the reason; when the retry fails
too, the call is given up, and a firm with no answer at all gets no decision. The learning note
counts them; to see each one,

```
docker compose exec lead-radar lead-radar answers
```

lists the latest run's answers that did not parse, or another run's with `--run`: why, what the
retry brought, and how long each quote was. Each is parsed again, so the report also says when
one parses now. On run n8n-59, after the lesson about short quotes asked for whole sentences, it
showed a quote of 611 characters, past the schema's 500.

### Reasons in another language

The prompt asks for the opener in the website's main language when the profile has an opener in
it (Ukrainian, Russian, English), and in English otherwise; it says nothing of the reasons, and
in the live runs some came out in English on Ukrainian sites ("Handling business disputes and
collecting debt"). A reason should be in the opener's language, since it sits beside its quote
and the opener in Airtable. The code counts the reasons that are not: in English or Russian under
a Ukrainian opener, in English or Ukrainian under a Russian one, in Cyrillic under one in
English. A reason counts as English when most of its letters are Latin and it has at least two
lowercase words of three letters or more, so a Ukrainian reason that names tools (CRM, 1C,
Telegram) does not. A Cyrillic reason is Ukrainian or Russian when it has letters (і, ї, є, ґ or
ы, э, ъ, ё) or small words ("і", "та", "що" or "и", "что", "или") that only that language has,
and none that only the other has; one with neither, or with both, is not counted under a Cyrillic
opener. Airtable on 18 December had two Russian reasons beside Ukrainian openers ("Подготовка и
обработка…", "Сортировка и маршрутизация…"). Such a reason is kept, as its quote is on the site;
the firm gets a note, and the learning note counts the firms.

## Data and the rules it keeps

- **OpenStreetMap** data is open under the ODbL: use is free with the attribution
  "© OpenStreetMap contributors". The extract comes from Geofabrik's free download server,
  about once a week, over https only and checked against the `.md5` file published beside
  it.
- **No Overpass server.** The main one, overpass-api.de, is for the OpenStreetMap community,
  and its policy rules out commercial use in nearly all cases; the free alternatives were
  months out of date or failing. The story is in [docs/DECISIONS.md](docs/DECISIONS.md).
- **Websites** are read as robots.txt allows (RFC 9309), at most four requests per site.
- **Sources that were not used**, and why, are in [docs/DECISIONS.md](docs/DECISIONS.md):
  LinkedIn and Google Maps forbid scraping, and Adzuna's terms forbid contacting the employers
  found through it.
- **Personal data**: company-level data only. Role mailboxes, business phones, no names of
  people. Each lead keeps its source and the date of the check.
- **Saved pages**: the HTML each firm was judged on is kept, compressed, for the last 5 runs and
  for labelled and reviewed firms. HTML compresses about tenfold, so a firm's pages take tens
  of kilobytes.
- **Do not contact**: `lead-radar dnc add <site>` blocks a site and deletes what was stored about
  it, its saved pages, label, reviews, Stage and the lessons drawn from it included (delete its
  Airtable row by hand). `dnc list` and `dnc remove` manage the list.
- **Nothing is sent automatically.** Before a first message to a firm in the EU, the agency needs
  its legal basis (usually a documented legitimate interest) and an opt-out in the message.

## Limits

- OpenStreetMap does not list every firm, and in Ukrainian cities offices are mapped unevenly.
  The summary says how many firms were found; a thin area is a reason to add a source, not to
  scrape one (see ARCHITECTURE.md, "Another lead source").
- The map copy is up to six days old. When Geofabrik cannot be reached, the old copy is used
  and the service logs a warning; only without any copy does *Find firms* fail (a scheduled
  run then sends an alert through the error workflow).
- The model's fit for the firms that qualify is mostly 80 or more (68 to 91, median 82, on
  the first map run), so most leads come out A. `priority_a_at` in the profile sets where A
  starts; 85 would have made 5 of those 16 an A.
- The model's score for the same website still moves a few points from run to run. The margin
  stops grades from flickering, but a firm whose score moves 5 points past a line changes grade,
  and one the answers split on can change decision. A kept grade can sit up to 5 points outside
  its band, such as a B at 82; the review marks it "grade kept". Moving a line in the profile
  starts the grades again from the scores, so the change shows at once.
- Some sites ignore the request for their Ukrainian version. Of the two that changed language
  between runs, doba.ua answered in Ukrainian on the last run, but msp.ua still answered in
  Russian, so its opener is in Russian.
- Websites on the map go stale: on the first map run in Kyiv, 9 of 37 did not answer (5
  failed name lookups, 2 broken certificates, a server error and a refusal). A site that https
  cannot reach is tried once over plain http; the summary counts the ones that still did not
  answer.
- A reason's quote must be on the site, but nothing checks that it supports the reason: a
  slogan can stand in for evidence. The person reading the lead is that check.
- Nothing checks the reviewer. Until people set stages or labels, its decisions are most of the
  references, so the lessons teach the model to judge as the reviewer does, and a test can only
  show that a lesson set does no harm against those references. A firm on the test half needs a
  reference before it can test anything, so the first lesson sets may wait a few runs.
- Text hidden by a page's stylesheet, rather than by its markup, reaches the model. The quote
  check and the person reading the reasons are the guard against what it says.
- Each call to the service works its firms within the request: up to 8 firms, about 90 s at
  worst. For hundreds of firms per run, move the work to a queue and a worker (see
  docs/DECISIONS.md).
- The workflows were tested on n8n 2.50.7. n8n 3.x runs only as a Docker image: set
  `N8N_VERSION` and check *Settings → Migration Report* before relying on it.

## Layout

```
src/lead_radar/
  contracts.py     shared types: candidate, signals, the model's answer, the result, the profile
  signals.py       HTML to visible text and facts (pure)
  qualify.py       the prompt, the checks on the answer, the score and the decision (pure)
  quotes.py        the quote check: which reasons stay, and why the rest were dropped (pure)
  quote_causes.py  why a quote is not on the site: the closest text and the cause (pure)
  letters.py       the alphabet a text is written in, and Ukrainian or Russian letters (pure)
  osm.py           the area from its boundary, inside or not, map objects to firms (pure)
  osm_extract.py   the map file: download, weekly refresh, the pyosmium passes, saved scans
  website.py       reads a site: robots.txt, public addresses, limits; saved sites for tests
  llm.py           OpenAI, Ollama and the rules baseline
  store.py         SQLite: each firm's latest check, every run's decisions, do-not-contact,
                   model call traces, the pages each firm was judged on, labels, the lessons
                   in use
  learning_store.py  the learning step's records: reviews, Stages, lesson sets and their tests
  migrations.py    the database schema, as numbered migrations
  service.py       one batch of firms, end to end
  review.py        a run as text for a person, and what changed between two runs (pure)
  labels.py        the label sheet: CSV out, labels back in (pure)
  agreement.py     decisions against labels: precision, recall, differences (pure)
  labelling.py     the labels commands' work, between the store and the sheet
  quote_report.py  the quotes command: a run's answers and saved pages checked again, as text
  answer_report.py the answers command: a run's answers that did not parse, parsed again
  lessons.py       references, mistakes, lessons and the test that keeps them (pure)
  learning.py      the learning step: stages, the reviewer, the test runs on saved pages
  evaluation.py    the eval on saved websites, and the labelled-firm eval on saved pages
  api.py, cli.py   the HTTP API for n8n, and the lead-radar command (cli_learning.py has the
                   labels, learn, lessons, quotes and answers commands; cli_common.py what
                   they share)
  wiring.py, config.py, airtable.py, n8n.py
  profiles/        automation-agency.yaml, recruiting-agency.yaml
n8n/workflows/     Lead radar, Lead radar · notify, Lead radar · errors
n8n/tests/         tests of the Code nodes and of the workflow files
evals/             cases.yaml and the saved websites
tests/             the Python tests
```

## Checks

```
make check
```

runs the formatter and linter (ruff), strict type checking (mypy), the Python tests with branch
coverage (at least 93%), and the workflow tests (`node --test`): the JavaScript of each Code
node run straight from the workflow files, plus checks that the files hang together.
The workflow tests need Node.js (tested with 22 and 24).

Map data © OpenStreetMap contributors, available under the Open Database License.
