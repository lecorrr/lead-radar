# Changelog

## 0.6.7 (2026-12-18)

Airtable after 0.6.6 had no English reason beside a Ukrainian opener (those in English were beside
English openers, on sites whose home page is in English), but two Russian ones: "Подготовка и
обработка…" for mlc.org.ua and "Сортировка и маршрутизация…" for nlf.com.ua. 0.6.6 told Latin from
Cyrillic only.

- A Cyrillic reason is Ukrainian or Russian when it has letters or small words that only that
  language has ("і", "та", "що"; "и", "что", "или") and none that only the other has
  (`letters.language_of`); otherwise its language is not known and it is not counted under a
  Cyrillic opener. A Russian reason under a Ukrainian opener, and a Ukrainian one under a Russian
  opener, now count as not in the opener's language, with the same note, count and lesson.
- The baseline test checks the language of the rules' reasons, not only their alphabet.

## 0.6.6 (2026-12-18)

The prompt sets the opener's language and says nothing of the reasons', and in the live runs some
reasons came out in English on Ukrainian sites: 2 of the 10 reasons dropped in n8n-53, and a
half-English one earlier. A reason sits beside its quote and the opener in Airtable.

- A kept reason not in the opener's language is counted: in English under an opener in Ukrainian
  or Russian, in Cyrillic under one in English (`qualify.in_other_language`). A reason counts as
  English when most of its letters are Latin and it has two lowercase words of three letters or
  more, so one that names tools (CRM, 1C, Telegram) does not. It is kept, as its quote is on the
  site; the shown answer's are noted in Airtable, and the result records all
  (`reasons_in_other_language`; None in results stored before).
- The learning note counts the firms with such a reason; at 15% of the run's firms a check lesson
  asks for every reason in the opener's language, and the lesson test counts such a firm as a
  mistake.
- The rules baseline writes its reason in the opener's language too.
- The letter counting moved from `quote_causes.py` to `letters.py`, which both checks use.

## 0.6.5 (2026-12-18)

On n8n-59, the second live run with the lesson about short quotes, one answer did not parse: asked
for whole sentences, the model quoted a passage of 611 characters, past the schema's 500. Its
retry parsed. The test that decides whether a lesson set is used could not have seen it: it
counted wrong decisions and dropped reasons only, and a firm whose answers all failed got no
decision and so counted as no mistake at all.

- The test counts, for each firm, an answer that did not parse and a firm left without a
  decision, beside a decision against the reference and a reason dropped. A lesson that breaks
  the answers no longer passes by fixing decisions (two tests show both ways on 0.6.4).
- `lead-radar answers` lists a run's answers that did not parse (the latest run unless `--run`
  names one): why, parsed again, what the retry brought, and how long each quote was.
- The store reads a run's calls back (`calls_of`) and names the latest run with one
  (`latest_call_run`); the number of attempts per call is `qualify.ANSWER_ATTEMPTS`, and a firm
  whose answers never parsed now says "no answer of the model parsed in 2 attempts".

## 0.6.4 (2026-12-18)

Set 3, with the lesson about short quotes, went into use after the live run n8n-53, and the next
run had a reason dropped in 3 firms instead of 5. A new set was drawn from the latest run alone,
so a check lesson that works stops being called for: the next set, drawn for a reviewer's
mistake, would leave it out, and would replace the set with it on a tie in the test.

- A new set keeps the check lessons of the set in use, beside those the run calls for, in one
  order (`lessons.merge_check_lessons`). They leave when a person turns the set off. A test of a
  new set now measures what is new in it.
- A check lesson in the wording of 0.6.0 to 0.6.2 is not kept; if its problem comes back, so
  does the lesson, in the current wording.

## 0.6.3 (2026-12-18)

`lead-radar quotes` on the three live runs: 26 of 30 dropped reasons had a quote under 4 words,
a heading or the name of a service, and 4 were not on the site. The quote lesson in use, and the
learning note, took every dropped reason for a quote not on the site.

- A dropped reason records why: too short, not on the site, or an earlier reason's quote again
  (`unbacked_by` on the result; results stored before keep only the count). The flag in
  Airtable's Notes and the learning note say it, e.g. "9 quote(s) under 4 words".
- The learning step writes a lesson for each way the run's quotes failed. For short quotes:
  quote a sentence of 4 to 30 words that shows the reason, or leave the reason out. The lesson
  about copying exactly comes only for quotes that were not on the site. Each such lesson now
  says it is for every firm, since the heading over all lessons says a lesson is about the firm
  it describes.
- The check keeps a quote whose words are on the page with another space or mark between them,
  or with a Latin letter for a Cyrillic one, from the start of a word to the end of one, and
  stores the page's own wording. A list with bullets (n8n-47, expatpro.co) was dropped before.
  Rereading an older run, `quotes` may count fewer dropped reasons than the run did.
- `quotes`: a too-short quote says whether its words are on the page.

## 0.6.2 (2026-12-18)

Five firms of every live run had a reason dropped because its quote was not on the site, before
and after the quote lesson came into use. This version shows why.

- `lead-radar quotes` lists a run's dropped reasons: each quote beside the closest text on the
  run's saved pages, how alike they are, and a likely cause: look-alike characters, spacing or
  punctuation, joined from different places, words left out, changed words, another language,
  or the model's own words. It makes no model call. It counts each firm's dropped reasons again
  and says when the count is not the run's.
- The thresholds are measured on the eval sites: the closest text to an unrelated quote from
  another firm's site is 0.4 to 0.5 alike on three full pages (up to 0.81 for four words), a
  near copy 0.88 or more. On 40 quotes of each kind and length made from those sites, joined
  quotes and quotes with words left out got their cause every time, near copies 37 to 40 times,
  and an unrelated quote of four words was taken for changed words 3 times.
- The quote check moved from `qualify.py` to its own `quotes.py`, unchanged: the prompt and
  every decision are the same as in 0.6.1.

## 0.6.1 (2026-12-18)

From the first live runs of the learning step.

- A lesson set that waited for a test is marked replaced when a later set is stored. Only the
  newest set is ever tested, but 0.6.0 left the older one listed as waiting: after the first
  two live runs, `lessons` showed set 1 waiting beside set 2, the same lesson, in use. A
  migration marks the sets 0.6.0 left that way.
- The README gives the reviewer's measured cost: $0.15 and $0.13 for 10 firms on the first two
  runs, about $0.014 a firm, against an estimate of $0.30 to $0.70.
- The README and `make airtable` say to add the Stage choice *Not a fit* in the field's
  settings. Typed into a cell, as 0.6.0 suggested, it would also mark that lead as not a fit.

## 0.6.0 (2026-12-17)

0.5.0 measured the decisions against a person's labels, but labelling needs someone who knows
the agency's customers. This version learns from its mistakes without one: a stronger model
judges some of each run's firms again, the stages people set in Airtable count as outcomes, and
the mistakes become short lessons in the model's prompt once a test shows they do no harm.

- After each run n8n reads the leads whose Stage is *Meeting* or *Not a fit* from Airtable
  (page by page) and posts them with the run's id to the new `/api/v1/learn`. A learning note
  follows the summary in Telegram. Reading Airtable and learning continue on error, so a
  failure there only shows in the note; the run's leads are in Airtable already.
- The reviewer, `gpt-6.2-sol` reasoning `high` by default, judges up to 10 of the run's firms
  again on the pages they were judged on: the unsure ones first, then a few at random. A firm is
  reviewed once. `LEAD_RADAR_REVIEWER` (`auto`, `openai`, `baseline`, `off`) and
  `LEAD_RADAR_REVIEW_LIMIT` set it; `auto` uses OpenAI when its key is set.
- Each firm's reference is a person's label, else its Stage, else the latest review. The note
  counts the run's decisions against them, and the code's own checks: reasons dropped for a quote
  not on the site, answers that did not parse.
- Mistakes become lessons, one line each, written by code from fixed facts (the kind of firm,
  what the model decided, what the reference found) and never from page or model text. Lessons
  come from one half of the firms only; a new set is judged on the other half, on saved pages,
  against the set in use, and is used only if it makes no more mistakes. Decisions made with
  lessons carry the set in their prompt version (`qualify-v2+L3`); without lessons the prompt is
  exactly that of 0.5.0.
- `lead-radar lessons` lists the lesson sets with their tests; `lessons off` stops the set in
  use. `lead-radar learn` runs the step by hand. `doctor` names the reviewer and the lessons in
  use.
- Airtable's Stage has a new choice, *Not a fit*. `make airtable` creates it in a new table and
  names it for an existing one, where it is added by hand (Airtable's API cannot add a choice).
- Pages a review points at are kept past the last 5 runs. `dnc add` also deletes a firm's
  reviews, its Stage and the lessons drawn from it.
- Settings that `.env.example` documents but `compose.yaml` did not pass into the container now
  reach it: `LEAD_RADAR_OPENAI_REASONING_EFFORT`, `LEAD_RADAR_CONCURRENCY`,
  `LEAD_RADAR_LOG_LEVEL`, and the new reviewer settings. A test keeps the two files in step.
- The database has a new migration, which runs on start. The workflows changed: run
  `make n8n-setup` again.

## 0.5.0 (2026-12-17)

The eval's 17 cases show that the pipeline and its checks work, but they were written for this
project, and the rules pass all of them. This version measures the decisions on real firms,
labelled by a person.

- Every run keeps the pages each firm was judged on, compressed, beside the decision: for the
  last 5 runs, and for as long as a label points at them. `dnc add` deletes them with the rest.
- `lead-radar labels export` writes a run's firms whose website was read as a CSV sheet to label
  in any spreadsheet. The sheet is blind: name, website, category and city, and no decision, so
  the decision cannot sway the label. Cells a spreadsheet would run as a formula are written as
  text.
- `lead-radar labels import` reads the filled-in sheet back, with commas or semicolons. Any
  problem refuses the whole sheet and names its rows; a label must name a firm its run checked.
- `lead-radar labels report` sets a run's decisions against the labels without calling the
  model: agreement, precision and recall with 95% intervals, leads per grade, and every firm
  where the two differ, with the model's reason and the person's note.
- `lead-radar labels eval` asks the model again about the labelled firms, through the service
  as n8n runs it, on their saved pages instead of the live websites, so a new model or prompt
  is judged on what the old decision was made from. Several trials show how steady the
  decisions are.
- `doctor` counts the labels and saved pages. The database has a new migration, which runs on
  start.

## 0.4.2 (2026-12-17)

From preparing the recorded demo, where checking a quote on a firm's site by hand failed and a
B at 68 next to a C at 68 needed explaining.

- A kept reason's quote is now in the site's own words: the model may change the case or the
  apostrophes when it copies a quote, and the check compares the two leniently, so the quote it
  wrote could be missing from the page as written. Its place on the page is mapped back from the
  lenient comparison.
- Each reason carries a link that opens its page at the quote (a text fragment, `#:~:text=`):
  current browsers scroll to the quote and highlight it. A quote longer than eight words is
  named by its first and last four, which highlights all of it.
- Airtable has two new fields, which `make airtable` adds to an existing table: **Quote link**,
  the first reason's link, and **Notes**, what a person should know about the decision (a grade
  the margin kept, answers that split, a reason dropped for a quote not on the site). Both are
  cleared when a run has none, unlike the other fields, so an old note never outlives its run.
- `lead-radar doctor` says when the map copy expires: the first search after that downloads a
  new one, about 23 minutes, so a live run should come before it.
- Commands no longer print a log line for every HTTP request (httpx and httpcore log at WARNING
  unless `LEAD_RADAR_LOG_LEVEL=DEBUG`).
- The README says uv is needed for the setup commands; three comments that still described the
  answer with the middle fit now describe the middle score.

## 0.4.1 (2026-12-09)

Docs only: the live measurement of 0.4.0. Two runs of the same 40 Kyiv firms changed 1 decision
and no grade, one grade being held by the margin, against 2 decisions and 6 grades with 0.3.0;
the scores moved 1 point in the middle case and 8 at most. The decision that changed belongs to
a firm the model cannot settle on. Of the two sites that had switched language between runs,
doba.ua answered in Ukrainian on the last run, while msp.ua still answered in Russian.

## 0.4.0 (2026-12-09)

Two runs of 0.3.0 on the same 40 Kyiv firms changed 2 decisions and 6 grades, no better than
one answer per firm. The 196 stored answers of three runs showed why (docs/DECISIONS.md, 4),
and the rule below was chosen by replaying them: on the same two runs it gives 1 decision and
2 grades changed.

- Every answer is checked and scored on its own, and the firm's decision comes from all of
  them: the score is the middle of the answers' scores (of two, the lower), and most answers
  must find that the firm fits, offer a pitch and back a reason with a quote. Before, the
  answer with the middle fit decided alone, so its size was never compared, and an A lead was
  dropped because that one answer quoted two words, too few to count as evidence.
- A firm graded before keeps its grade until its score is `grade_margin` points past that
  grade's band (5 in both profiles; a new required setting under `scoring`): a B stays a B
  from 65 to 84. The margin is for the model's noise, so it holds only while the profile's
  lines stay as they were: after a line moves, the grades start again from the scores, and
  raising `priority_a_at` shows at once. A result marks a kept grade and the lines it was
  given under; `lead-radar review` shows it, and `compare` counts the grades held by the margin.
- Websites are asked for the profile's languages in order (`Accept-Language: uk, ru;q=0.9,
  en;q=0.8`): a site answered in Ukrainian on two runs and in Russian on the third, and the
  model read different text.
- A result carries every answer's score and how many answers held; the review shows a firm's
  score with each answer's score, says when not all answers held, and sums up the qualified
  firms by score, which is what the lines are compared with.
- The Telegram summary counts the cleared rows apart from the leads written: "0 new, 16
  updated, 2 cleared (no longer qualify)" instead of "0 new, 18 updated; 2 no longer qualify",
  which read like 20 rows.

## 0.3.0 (2026-12-09)

From three runs of the same 40 Kyiv firms: between the last two, 2 of the 28 firms the model
judged changed decision and 5 of the 17 that qualified both times changed grade, one score by
20 points.

- The model is asked three times per firm, at once, and the answer with the middle fit is
  kept (of two, the lower). `LEAD_RADAR_MODEL_CALLS` sets how many (1 to 5). A call that fails
  is left out; when all fail the firm is skipped as before. Ollama at temperature 0 and the
  rules give the same answer every time, so they are asked once.
- A result carries the fit of the answer kept and of every answer; `lead-radar review` shows
  them and how far apart a firm's answers were, and each model call keeps its number.
- Every run's decisions are kept (migration 2), so `lead-radar review --run` shows an older run
  in full, and the new `lead-radar compare` prints what changed between two runs: decisions,
  grades and how far the scores moved.
- The new `lead-radar recheck` makes the stored firms due again, keeping their history and the
  do-not-contact list; it replaces deleting the database before a demo run.
- A lead that qualified on its last check and is rejected now is marked `dropped`: n8n clears
  its Airtable row's priority, pitch and opener and writes the reason and date in *Why*, and
  the Telegram summary counts these rows. Before, the old row stayed as it was.
- `lead-radar dnc add` also deletes the firm's run history and the model's answers about it.
- The service's user agent names its real version.

## 0.2.4 (2026-12-09)

From the second run on the map file (the same 40 Kyiv firms, on a fresh database):

- A firm on a host that many firms share is now known by its page, not the host. A notary's
  website was a Google Sites page, so its key was `sites.google.com`: a second firm on Google
  Sites would have been skipped as the same website, one do-not-contact entry would have
  blocked them all, and Airtable would have merged them into one row. On Google Sites,
  Facebook, Instagram, Linktree and Telegram the key now keeps the path that names the firm
  (`sites.google.com/view/<site>`).
- A rejection made before the website is read (a chain, a category outside the profile, an
  unusable address) is now stored, so `lead-radar review` lists it: the Telegram summary
  counted 20 rejected and the review 19, the missing one an insurer's branch rejected as part
  of a chain. It is made again on the next run, since it rests on the profile and the map.
- Openers are in Ukrainian, Russian or English, as the site is, and in English for a site in
  another language (prompt `qualify-v2`). Both profiles gained a Russian stock text: a
  Russian site whose opener broke a rule got the English one. The stock texts' languages are
  the opener's languages, and a profile must name them by two-letter code.
- Every firm's decision is logged, the second firm with the same website in a batch
  included; before, `docker compose logs` showed one of the run's two such skips.
- README: the second run's numbers (18 qualified, the first run's 16 among them, in 38
  seconds), and a limit: a firm near a threshold can land on either side from one run to the
  next.

## 0.2.3 (2026-12-06)

Documentation only, with the numbers of the first run on the map file (0.2.2, Kyiv):

- README: 40 of Kyiv's 75 firms with a website taken, 37 checked, 16 qualified (A 12, B 3,
  C 1), 21 turned down, 9 of them because the website did not answer; the model's cost per
  firm ($0.00053); and a limit: the model's fit for qualified firms is mostly 80 or more, so
  most leads come out A unless `priority_a_at` is raised.
- ARCHITECTURE and DECISIONS: the real download (887 MB in 22 min 47 s) and what the map holds
  (2,229 tagged objects in Ukraine, 334 in Kyiv, 75 with a name and a website).
- README: a run soon after another skips the firms that one checked (they are checked again
  after 90 days, or 7 when the site did not answer), and how to start the database afresh to
  check them again.

## 0.2.2 (2026-12-06)

- The map file is downloaded over https only, redirects included. Geofabrik has moved
  Ukraine's file to `europe/ukraine/`, and its redirect from the old address names a
  plain-http one; the first real download followed it, so the file and its checksum came
  unencrypted. A redirect to http is now asked for over https, and the default address is the
  new one.
- The download logs a line every tenth of the file, and its time and speed at the end: the
  first real one ran at 0.6 MB/s with no output for over 20 minutes, which looked stuck.
- A copy of the map is used for 6 days instead of 7 (`LEAD_RADAR_MAP_MAX_AGE_DAYS`). The
  weekly run comes a little under 7 days after the last download, so with 7 the map was only
  refreshed every other week.
- *Find firms* in n8n waits up to 45 minutes instead of 20, for the weekly download at that
  speed.
- The first real scan of Ukraine was killed for memory (510 MB, over the container's 512 MB
  limit) right after the download. A block of large relations unpacks to tens of MB, and
  libosmium unpacked several at once with up to 20 waiting. The scan now unpacks two at a
  time with one waiting (`OSMIUM_MAX_INPUT_QUEUE_SIZE` and `OSMIUM_MAX_OSMDATA_QUEUE_SIZE`,
  set unless already set), which cut the peak on a synthetic map of large relations from
  714 MB to 287 MB, and the service's container has 1 GB.

## 0.2.1 (2026-12-06)

- The image installs libexpat1. pyosmium's wheel loads it from the system and the slim Python
  image leaves it out, so the 0.2.0 service stopped at start with "libexpat.so.1: cannot open
  shared object file".
- CI builds the image and checks that the service starts in it and answers `/health`. The
  tests run on the runner's Ubuntu, which has the library, so they could not see this.

## 0.2.0 (2026-12-06)

The firms now come from a map file instead of an Overpass server. The second live run stopped
at the map lookup: overpass-api.de was full, and its policy rules out commercial use in nearly
all cases. The third stopped there too: private.coffee's server, which allows this use,
answered with something that was not JSON, and its data is months behind.

- The service downloads Geofabrik's extract of Ukraine (842 MB, rebuilt daily) at most once a
  week, checks it against the `.md5` published beside it, and keeps the old copy when a
  refresh fails. It finds the area's boundary and the firms inside it with pyosmium, in five
  filtered passes, and saves each scan, so a second search on the same copy is instant.
- New route `POST /api/v1/firms` (profile and area in, candidates out, with the date of the
  map data) and new command `lead-radar firms --area <relation id>`, whose `--json` output is
  the input of `qualify`.
- n8n: *Find firms (lead-radar)* calls the service; the *Get profile*, *Overpass query* and
  *Find firms (OpenStreetMap)* nodes and the `overpass_url` field are gone. Mapping map
  objects to candidates moved from a Code node into `osm.py`, with its tests. The digest says
  how many of the area's firms a run took and how old the map data is.
- New settings `LEAD_RADAR_MAP_URL`, `LEAD_RADAR_MAP_DIR` and `LEAD_RADAR_MAP_MAX_AGE_DAYS`;
  `lead-radar doctor` shows the copy of the map on disk.
- `lead-radar review` before any run says to run the workflow first, on stderr.
- README: *Execute* is the button's name in n8n 2.x.

Upgrading: load the workflows again (`make n8n-setup`), because the *Lead radar* workflow
changed.

## 0.1.3 (2026-12-06)

From the first live run (37 firms in Kyiv):

- The score no longer adds points for a careers page and a missing client portal: the model
  sees both in its prompt, so they were counted twice and 15 of 18 leads came out A. The rules
  baseline weighs them in its own fit instead, so its eval results do not change.
- A website that https cannot connect to (no TLS, a broken certificate) is tried once over
  plain http, and a site that still fails says why: a failed lookup, a refused connection, TLS.
- Results say which part of reading the site failed (`site_error`), and the summary counts the
  websites that did not answer apart from the firms that were turned down.
- `lead-radar review` prints every firm of a run with the model's own fit, the reasons, the
  opener and what the model calls cost.
- README: the measured cost per firm and the eval result for gpt-6-luna.

## 0.1.2 (2026-12-06)

- The service no longer takes a port on the machine: n8n reaches it on Docker's network. This
  avoids a clash with any other program on port 8000.
- n8n's editor port is a setting, `N8N_PORT` in `.env` (default 5678).
- Model errors name their cause, in `lead-radar doctor` and in the reasons of skipped firms:
  "Connection error." now says whether the name lookup or the connection failed.

## 0.1.1 (2026-12-05)

Documentation only.

- README: a local model is reached from the service in Docker. The option of running the service
  on the host is gone: n8n in Docker could not reach it there.
- README and .env.example: how to open Ollama to the containers and keep it closed to other
  machines; the workflow tests need Node.js.

## 0.1.0 (2026-12-05)

First version.

- n8n workflows: weekly search of OpenStreetMap, qualification in batches, Airtable upsert,
  Telegram summary, an error workflow and a notify sub-workflow.
- The lead-radar service: website reader with robots.txt and public-address checks, signals
  by code, one model call per firm with a strict schema (OpenAI, Ollama or rules), quote
  checks, scoring and decision by code, SQLite store with recheck dates, do-not-contact list
  and model call traces.
- Two profiles: automation-agency and recruiting-agency.
- An eval of 17 firms with saved websites, and the tests: 203 in Python, 16 for the workflows.
- Run end to end in n8n 2.50.7 against stand-ins for Overpass, Airtable and Telegram.
