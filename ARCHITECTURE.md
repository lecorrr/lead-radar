# Architecture

## The parts

```
n8n "Lead radar" (weekly schedule, or by hand)
  Config ─► POST /api/v1/firms (profile, area) ─► lead-radar service
                     the area's firms from the OpenStreetMap extract, which the service
                     downloads from Geofabrik about once a week and reads with pyosmium
  ─► Firms to batches (Code) ─► POST /api/v1/qualify, 8 firms per call ─► lead-radar service
  ─► Leads to Airtable records (Code): qualified leads with a quote link and notes, and leads
     that no longer qualify with their priority, pitch and opener cleared ─► upsert to
     Airtable, 10 per call, merged on "Lead key"
  ─► Digest (Code) ─► "Lead radar · notify" sub-workflow ─► Telegram
  ─► Outcomes from Airtable: the leads whose Stage is Meeting or Not a fit, page by page
  ─► Learn request (Code) ─► POST /api/v1/learn ─► lead-radar service
                     stores the stages, has the reviewer judge some of the run's firms again
                     on their saved pages, draws lessons from the mistakes and tests them
  ─► Learning note (Code) ─► "Lead radar · notify" ─► Telegram
errors in any of them ─► "Lead radar · errors" ─► "Lead radar · notify" ─► Telegram
  (reading the stages and learning continue on error: the note says what failed)
```

n8n owns the schedule, the order of the steps and the systems a person sees: Airtable and
Telegram. The Python service owns the data work and the judgement: which firms are in the
area, and what counts as a good lead and why. It reads the map file and websites and calls the
model, but it never contacts a firm and never writes to the CRM.

## Modules

The service is one flat package, `src/lead_radar/`, about 4,000 statements.

| File | Owns | May import |
|---|---|---|
| `contracts.py` | The shared types: candidate, request and response, page, signals, the model's answer, the profile; the two error types the adapters raise | pydantic |
| `signals.py` | **Logic.** HTML to visible text, links worth following, role mailboxes, phones, contact form, client portal, careers page, chat widget, language | contracts, bs4 |
| `qualify.py` | **Logic.** Website address checks, the prompt (versioned) and its JSON schema, which parts of each answer survive (pitch, opener; quotes through `quotes.py`), each answer's score, the decision from all of them and the grade margin | contracts, signals, quotes |
| `quotes.py` | **Logic.** The quote check: a reason stays when its quote is on a page the model saw, as written or by its letters alone; why each dropped reason was dropped; the kept quote in the site's wording and a link to it | contracts, signals |
| `quote_causes.py` | **Logic.** Why a quote is not on the pages: the closest text and a likely cause | contracts, letters, quotes, signals |
| `letters.py` | **Logic.** The letters of a text: Latin or Cyrillic, and the letters only Ukrainian or only Russian use; the language of a reason, from those letters and the small words only one of the two has | |
| `osm.py` | **Logic.** An area from its boundary ways (joined end to end into rings), inside or not (even-odd over all rings), map objects to candidates | contracts |
| `osm_extract.py` | The map file: download with the .md5 check, weekly refresh, the old copy kept when a refresh fails; five filtered pyosmium passes; one search at a time, with saved scans | contracts, osm, httpx, osmium |
| `website.py` | Reading a site: robots.txt, public-address check before every request, redirects, size and time limits; the saved-sites stand-in | contracts, signals, httpx |
| `llm.py` | OpenAI (Responses API, strict schema, not stored), Ollama (local, schema-held), and the rules baseline | contracts, qualify, openai, httpx |
| `store.py` | SQLite: each firm's latest check and when to look again, every run's decisions, the do-not-contact list, a trace of every model call, the pages each firm was judged on (the last 5 runs, and labelled and reviewed firms), a person's labels, the lesson set in use | contracts, migrations |
| `learning_store.py` | The learning step's records on the same database: the reviewer's decisions, the stages read from Airtable, the lesson sets with their tests | contracts |
| `migrations.py` | The schema as numbered migrations, never edited once shipped | |
| `service.py` | One batch: skip, read and keep the pages, assess with the lessons in use, check, decide, store, per firm, concurrently, each within a deadline | contracts, signals, qualify, store (types) |
| `lessons.py` | **Logic.** References from labels, stages and reviews; which firms to review; mistakes; lessons written from fixed facts; the half of the firms lessons may come from; the test that decides whether a lesson set is used; the learning note | contracts |
| `learning.py` | The learning step: stores the stages, runs the reviewer and the tests through the real `Qualifier` on saved pages, stores the outcome | lessons, learning_store, service, store, website |
| `config.py` | Settings from the environment (unknown `LEAD_RADAR_*` names are errors), profiles from YAML, `.env` setup | contracts |
| `wiring.py` | The only place that picks implementations; `doctor` | everything above |
| `api.py` | FastAPI: bearer token, body size limit, request ids, the four routes | service, osm_extract, wiring |
| `review.py` | **Logic.** A run as text for a person: every decision with the fit of each of the model's answers, the reasons, the opener and what the model calls cost; and what changed between two runs | contracts |
| `labels.py` | **Logic.** The label sheet: a run's firms as CSV without their decisions, a filled-in sheet read back (any separator, every problem named, all or nothing), what an import changes | contracts |
| `agreement.py` | **Logic.** Decisions against labels: agreement, precision, recall with Wilson intervals, leads per grade, the differences; several trials side by side | contracts, review |
| `labelling.py` | The labels commands' work: export, import, report and the labelled-firm eval, between the store and the sheet | labels, agreement, evaluation, store |
| `answer_report.py` | The `answers` command's work: a run's calls to the model from the store (`store.calls_of`), each answer that did not parse parsed again, with what its retry brought and how long its quotes were; the report as text | qualify, store |
| `quote_report.py` | The `quotes` command's work: a run's answers and saved pages from the store, each quote checked again and each dropped one explained, each firm's count compared with the run's; the report as text | quote_causes, quotes, qualify, signals, store |
| `cli.py`, `cli_learning.py`, `cli_common.py` | The `lead-radar` command; parses and calls. `cli_learning.py` has the labels, learn, lessons and quotes commands | everything |
| `evaluation.py` | The evals: cases on saved sites, and labelled firms on their saved pages, both through the real service | service, wiring, agreement |
| `airtable.py`, `n8n.py` | Setup: the Airtable table, and n8n's credentials and filled workflows | config |
| `profiles/*.yaml` | A domain: who the agency is, the ideal customer, map tags, pitches, scoring | |

`tests/test_boundaries.py` enforces the two rules that keep it modular: `contracts`,
`signals`, `qualify`, `quotes`, `quote_causes`, `letters`, `review`, `osm`, `labels`,
`agreement`, `lessons` and `migrations` load no I/O library (no httpx, openai, sqlite3,
FastAPI, pyosmium), and the adapters (`website`, `llm`, `store`, `learning_store`,
`osm_extract`) import no other adapter, no service and no wiring.

## Finding the firms

1. **The map file** (`osm_extract.MapFile`): a copy of Geofabrik's Ukraine extract (887 MB,
   rebuilt daily) in `LEAD_RADAR_MAP_DIR`. A copy is used for up to
   `LEAD_RADAR_MAP_MAX_AGE_DAYS` (6): the weekly run comes a little under seven days after
   the last download, so with 6 it always gets a fresh copy. The download logs its progress
   every tenth of the file and its speed at the end: the first real one took 22 min 47 s at
   0.65 MB/s, so *Find firms* in n8n waits up to 45 minutes. Every
   request is https, redirects included: Geofabrik's redirects name plain-http addresses, and
   those are asked for over https instead. A download goes to a temporary file, must match the `.md5` file published beside it (the sum
   from before or after the download, since Geofabrik rebuilds the file once a day), must be
   readable by pyosmium, and only then replaces the copy. When a refresh fails, the old copy
   is used and a warning logged; with no copy at all, the search fails and says why.
2. **The scan** (`osm_extract.scan_area`): five passes over the file, each filtered in C++:
   relations (the area's boundary, and firms mapped as relations), ways with the profile's
   tags, the outline's ways by id, nodes with the tags, and the locations of the nodes those
   ways need. Python sees only those objects. Memory is set by how many blocks of the file
   are unpacked at once, not by its size: a block of large relations can unpack to tens of
   MB, and with libosmium's defaults (a thread per core, queues of up to 20 blocks) the first
   real scan of Ukraine went past the container's 512 MB and was killed. The passes now use
   two threads and queues of one block: on a synthetic map of large relations, read by a slow
   loop, the peak fell from 714 MB to 287 MB at the same speed, and the container has 1 GB.
   On a synthetic file of 22 million objects (74 MB) the scan took 2.6 s on two cores.
3. **The area** (`osm.build_area`): the boundary relation's outer and inner ways joined end to
   end into closed rings. A way missing from the file, or a gap, is an error that names the
   relation. A point is inside by the even-odd rule over all rings, so a hole needs no role.
   On 98 real multipolygons from a Helsinki extract, this agreed with shapely on all 173,166
   point checks.
4. **Candidates** (`osm.firms`): an object counts when it has one of the profile's tags, a name
   (`name`, `name:uk` or `name:en`) and a website (`website` or `contact:website`). The first
   value of a `;` list is used, values are cut to the candidate's limits, and the list is
   sorted by map id, so n8n's weekly cursor points at the same place each time. On the real
   file of 5 December: 2,229 objects in Ukraine with the automation profile's tags, 334 of
   them inside Kyiv, 75 with a name and a website.
5. **Saved scans**: each scan is saved in `scans/` beside the map file, named by the copy, the
   area and the profile's tags. The next search on the same copy reads it instead of the
   file; a new copy drops the old scans.

## One firm, end to end

1. **Early answers**, no network: no website on the map → skipped. A website that is an IP
   address, has a non-web port or credentials in it → rejected. On the do-not-contact list →
   skipped. Checked in this run already → the stored answer again (a retried batch). Checked
   less than `recheck_after_days` ago → skipped. A chain branch (`brand` on the map) or a
   category the profile does not list → rejected. These rejections are stored, so the run's
   review lists them, and made again on the next run, since the profile and the map change.

   A firm is known by its site key: the website's host without `www.`, and on hosts that many
   firms share (Google Sites, Facebook, Instagram, Linktree, Telegram) the path that names the
   firm too, such as `sites.google.com/view/<site>`. Rechecks, the do-not-contact list and the
   Airtable row all go by the key, so two firms with one key count as one.
2. **Read the site** (`website.py`): robots.txt as RFC 9309 says (a 4xx means no rules; an
   unreachable robots.txt means do not read). The home page, then up to two pages of the same
   site picked by link text and path: careers first, then about or team, services, contacts.
   Every request goes only to a public address, checked again on each redirect; pages stop at
   1.5 MB; each request has 10 s. Every request asks for the profile's languages in order
   (`Accept-Language: uk, ru;q=0.9, en;q=0.8`), as a browser would: without it, two Kyiv sites
   answered in Ukrainian on one run and in Russian on the next; with it, doba.ua answered in
   Ukrainian on the last run, while msp.ua still answered in Russian. A site that cannot be read
   is rejected and looked at again in 7 days. The pages read are kept with the firm (a
   snapshot), compressed, so the decision can be checked later on exactly what it was made
   from (see *Checking decisions against a person*).
3. **Signals** (`signals.py`), by code: role mailboxes only (info@, office@; a personal address
   is never kept), phones, a contact form, a client portal, a careers page, a chat widget.
4. **Ask the model** (`llm.py` with `qualify.build_messages`): the profile, the firm's facts, the
   signals and up to 3,500 characters per page inside `<website>` tags, with the rule that the page
   is data, not instructions. The answer must follow a JSON schema; an answer that does not parse or
   validate is retried once with the reason (`qualify.ANSWER_ATTEMPTS`). The model is asked
   `LEAD_RADAR_MODEL_CALLS` times at once (3). A call that fails is left out; when all fail, the
   firm is skipped and tried next run. Ollama at temperature 0 and the rules repeat themselves, so
   they are asked once.
5. **Checks** (`qualify.judge_answer`, on each answer): each reason must quote the website, 4 words
   or more, or it is dropped (`quotes.check_quotes`). The quote is looked for after folding case,
   quotes and dashes; failing that, by its letters and digits alone with look-alike letters folded,
   from the start of a word on the page to the end of one. A dropped reason records why: too short,
   not on the site, or an earlier reason's quote again (`LeadResult.unbacked_by`; results stored
   before 0.6.3 keep only the count). A kept quote is stored as the site words it, and with a link
   that opens the page at it (a text fragment, `#:~:text=`). A kept reason not in the opener's
   language (`qualify.opener_language`) is counted (`qualify.in_other_language`, by
   `letters.language_of`): English or Russian under a Ukrainian opener, English or Ukrainian under a
   Russian one, Cyrillic under an English one. The pitch must be one the profile offers. An opener
   with a link, an email, a phone number, a price or more than 400 characters is replaced with the
   profile's stock text in the site's language. Each of these is a flag. The profile's stock texts
   (`opener_fallback`: uk, ru, en) are also the languages the prompt lets an opener use, and the
   order sites are asked in; a site in another language gets an English opener.
6. **Decision** (`qualify.combine`, code, not the model): each answer's score = the model's
   fit + the profile's adjustment for the firm's size − a penalty when there is no way to
   contact it. The careers page and the client portal are in the model's prompt, so the score
   does not add them again. An answer holds when it says the firm fits, offers a pitch the
   profile has and backs a reason with its quote. The firm's score is the middle of its
   answers' scores (of two, the lower); it qualifies when most answers hold and the score
   reaches `qualify_at`, and it shows the reasons, pitch and opener of the agreeing answer
   whose score is nearest. Priority A, B or C by thresholds, except that a firm graded before
   keeps its grade until the score is `grade_margin` (5) points past that grade's band
   (`qualify.keep_grade`): the score for the same website moves a few points between runs, and
   without the margin a firm near a line changed grade at most checks. The margin holds only
   while the profile's lines are the ones the grade was given under, so moving a line shows at
   once.
7. **Store**: the result, in the firm's latest check and in the run's history, when to look
   again, and each model call with its number, tokens, time, cost and raw answer. A firm that
   qualified on its last check and is rejected now is marked `dropped`, and n8n clears its
   Airtable row.

## Checking decisions against a person

The eval's cases show that the pipeline and its checks work; how well the service judges real
firms takes a person's labels.

1. **The sheet** (`labels.write_sheet`): `lead-radar labels export` writes the firms of a run
   whose website was read, sorted by name, as CSV (UTF-8 with the byte-order mark Excel needs
   for Cyrillic). It is blind: name, website, category and city, and no decision, score or
   reason, so the decision cannot sway the label. Cells that a spreadsheet would run as a
   formula (`=`, `+`, `-`, `@` first) are written as text, since the map and websites are
   written by anyone. Labels the firm already has are filled in.
2. **The import** (`labels.read_sheet`, `labels.label_changes`): the columns are found by name,
   the separator from the header (a spreadsheet in a Ukrainian locale saves with `;`), and the
   label words are a short closed list. Every problem is collected with its row number and any
   problem refuses the whole sheet. Each label must name a firm its run checked; the store
   enforces that in the same transaction, so a sheet from another database or with an edited
   key changes nothing. A label points at the run of the sheet it was last imported from, and
   that run's pages are what the eval reads.
3. **The report** (`agreement.py`): agreement, precision and recall with 95% Wilson intervals,
   leads per grade among the qualified, and each difference, the most confident first.
4. **The eval on saved pages** (`evaluation.run_label_eval`): the labelled firms go through the
   real `Qualifier` with `SavedSites` as its website reader, which serves the snapshot of each
   firm and nothing else, so no website is fetched and the inputs are the old decision's
   inputs. Everything after the read runs as it does for n8n: signals, required signals, the
   model asked `LEAD_RADAR_MODEL_CALLS` times, the checks and the decision. Each trial starts
   from an empty database, so nothing counts as checked recently and no grade is kept.

Snapshots are kept for the last 5 runs: the first snapshot of a new run deletes the older
runs' ones, except those a label or a review points at. `dnc add` deletes a firm's snapshots and label
with the rest.

## Learning from mistakes

The same parts check decisions without a person. After each run n8n posts the run's id and
the stages it read from Airtable to `/api/v1/learn` (`learning.Learner`); one learning step
runs at a time, so a retried request waits and then finds the work done.

1. **Stages** (`learning_store.replace_outcomes`): the profile's stored stages become what
   Airtable holds now. *Meeting* means a lead and *Not a fit* means not one
   (`lessons.LEAD_STAGES`, `NOT_LEAD_STAGES`); the other stages are not sent. When Airtable
   could not be read, n8n sends no list and the stored stages stay.
2. **The reviewer** (`LEAD_RADAR_REVIEWER`, `gpt-6.2-sol` reasoning `high`): up to
   `LEAD_RADAR_REVIEW_LIMIT` (10) of the run's firms that the model judged, picked by
   `lessons.unsure_first`: answers on both sides of the qualify line, then scores within 10
   of it, then a reason dropped, then firms drawn at random with the run id as the seed, so a
   retry draws the same. A firm already reviewed or labelled is left out. Each goes through the
   real `Qualifier` on its saved pages (`SavedSites`), with an empty in-memory database, one
   answer and no lessons, and the decision is stored as a review.
3. **References** (`lessons.references`): a person's label, else the stage, else the latest
   review. A label or review is tied to the run whose pages it judged, so it is compared with
   that run's decision; a stage is compared with the firm's latest decision.
4. **The note's counts** (`lessons.tally`): the run's decisions against their references, and the
   code's own checks: firms with a reason dropped, firms with a reason not in the opener's language
   (none counted for results stored before 0.6.6), answers that did not parse.
5. **Lessons** (`lessons.draw_lessons`, `lesson_from`): first the code checks' fixed lessons, in one
   order: those the run calls for (when 15% of the firms had a reason dropped, one for each cause
   the check recorded: too short, not on the site, repeated; none for reasons checked before 0.6.3,
   which recorded no cause; when 15% had a reason not in the opener's language, the language lesson;
   when 5% of the answers did not parse, the schema lesson), and those of the set in use
   (`lessons.merge_check_lessons`). A check lesson that works makes its problem stop showing, so a
   run no longer calls for it, and a set drawn without it could replace it on a tie; it leaves when
   a person turns the set off. Then one line per mistake, the newest first, at most 8 in all. A line
   is built only from fixed facts: the kind of firm from the profile, the model's verb, score, size
   and fit, and what the reference found; never a name, a quote or a reason, so neither a website
   nor a model writes into the prompt. Lessons come only from firms with an even CRC-32 of their key
   (`lessons.is_lesson_firm`).
6. **The test** (`Learner._consider`): the other half's firms with a reference and saved pages, the
   newest 30, are judged again through the real `Qualifier` on those pages, once with the set in use
   and once with the new set (`LEAD_RADAR_MODEL_CALLS` answers each). A firm counts one mistake for
   each of these (`lessons.count_test_mistakes`): a decision against the reference, a reason
   dropped, a reason not in the opener's language, an answer that did not parse (from the test's own
   calls, `store.calls_of`), and no decision at all. Without the last two, a lesson that broke the
   answers would have passed, a firm left without a decision counting as none. The new set becomes
   the one in use when it makes no more mistakes than the set in use; with fewer than 5 firms it
   waits as *pending*, until a later set replaces it. A set the same as the one in use, as a set a
   person turned off, or as the latest set tried on as many firms is not tried again.
7. **Use**: `qualify.build_messages` puts the set's lines after the rules of the system prompt
   and `qualify.prompt_version` names it (`qualify-v2+L3`), so every decision and model call
   says which lessons it was made with. Without a set the prompt is exactly `qualify-v2`. The
   rules baseline takes no lessons.

Why reasons are dropped (`lead-radar quotes`, `quote_report.report_dropped_quotes`): for a run
whose pages are saved, each answer a decision was made from (`store.answers_of`) is parsed
again and its quotes checked on the pages read again from the saved copies, the way the run read
them (`signals.page_text`). `quote_causes.explain` takes each quote not on the site through the
causes in order: the runs of two or more of the quote's words that a page has
(`_pieces`), grouped into passages: in pieces from different places is *joined*; every word in
order in one passage, aligned word by word, is *words left out*; most of them, or a run of words
at least 0.85 alike character by character, is *changed words*; then *another language*, when
the pages have none of the quote's language or a page in another language is at least 0.1 more
alike than any in the quote's; else *own words*. The same-language causes come first because a
Ukrainian page may hold an English sentence. Each firm's dropped reasons are counted again and
compared with the count the run stored, so the report says when the pages or the quote check
changed since. A too-short quote says whether its words are on the page at all.

Answers that did not parse (`lead-radar answers`, `answer_report.report_unparsed_answers`): every
call of a run as stored (`store.calls_of`), each answer that did not parse parsed again through
`qualify.parse_answer` for why, the call's next attempt for what the retry brought, and the
quotes' lengths when the answer is JSON (`qualify.load_answer`, the parser's own first step).

## State

| What | Where |
|---|---|
| Each firm's latest check and recheck date, every run's decisions, do-not-contact list, model call traces, the pages each firm was judged on, labels, reviews, stages, lesson sets | SQLite, `LEAD_RADAR_DB_PATH` (a Docker volume) |
| The map file and the saved scans | `LEAD_RADAR_MAP_DIR` (in Docker `/data/map`, on the same volume) |
| Qualified leads, and the stage a person gives them | Airtable |
| Workflows, credentials (encrypted with `N8N_ENCRYPTION_KEY`), executions | n8n's volume |
| Eval reports | `data/evals/`; the labelled-firm eval's in `evals/` beside the database |

The SQLite schema changes only by appending to `migrations.MIGRATIONS`; `PRAGMA user_version`
records how many ran, and a database newer than the code is refused. Migration 2 (0.3.0)
added the run history, filled from the latest checks, and the call number of a model call.
Migration 3 (0.5.0) added the saved pages and the labels. Migration 4 (0.6.0) added the
reviews, the stages and the lesson sets; migration 5 (0.6.1) marks as replaced the waiting sets
that 0.6.0 left behind a later set.
`lead-radar recheck` makes stored firms due again without touching either.

## Threat model

What can go wrong, and what was decided:

| Threat | Decision |
|---|---|
| Anyone on the network calls the API, runs up model costs or reads results | Bearer token of at least 32 characters, compared in constant time, on every route but `/health`. The service has no port on the machine: only n8n, on Docker's network, reaches it. n8n's editor is published on 127.0.0.1 only |
| A website address on the map points at an internal service (SSRF): `http://10.0.0.5`, a name that resolves to 127.0.0.1, a redirect to one | IP-address URLs are refused; every host is resolved and must be public before each request and each redirect. Residual risk: DNS rebinding between our check and httpx's own lookup; accepted for a scheduled job on a workstation |
| n8n's HTTP nodes are used to reach internal services | n8n runs with `N8N_SSRF_PROTECTION_ENABLED=true` and only the service's hostname allowed |
| A website tells the model to rate it highly (prompt injection) | The page is marked as data; the model has no tools and cannot send anything; reasons need exact quotes; the score and status are decided by code; an injection case is in the eval |
| The model invents facts or contact details | Quotes are checked against the page text; contacts come from code, never from the model; the opener is checked for links, emails, phones and prices |
| A website or a model's answer writes into the prompt through a lesson (lesson poisoning) | Lessons are built by code from fixed facts: the profile's label for the kind of firm, numbers and closed sets of words. No name, quote, reason or key reaches the prompt. A set is used only after a test on firms it was not drawn from |
| Learning makes the model worse | A new set must make no more mistakes than the set in use on other firms; `lead-radar lessons` shows every set and its test; `lessons off` stops the set in use; without a set the prompt is unchanged |
| The reviewer runs up costs | At most `LEAD_RADAR_REVIEW_LIMIT` (10) firms a run, each reviewed once, at most 16,000 output tokens a call; the note gives each run's cost |
| A huge page or a slow site stalls a run | 1.5 MB per page, 10 s per request, 90 s per firm, 4 firms at a time, 512 KB request bodies |
| Personal data is collected without need | Company-level data only: role mailboxes, business phones, no names. Each lead keeps its source link and check date. Saved pages are public business pages, kept for 5 runs. `dnc add` blocks a site and deletes what was stored, saved pages, labels, reviews, stages and lessons included. Nothing is sent to a firm automatically |
| A label sheet carries a formula that runs when it is opened (CSV injection) | Names and addresses come from the map and websites, which anyone can edit: a cell that starts with `=`, `+`, `-` or `@` is written with a leading `'`, so a spreadsheet shows it as text |
| Secrets leak | `.env` is git-ignored; n8n credentials are imported from a temporary file that the setup deletes; tokens are never logged |
| A source is overloaded by us, or used against its terms | The map comes from Geofabrik's free downloads, about once a week; no query server is asked (see docs/DECISIONS.md on Overpass). Websites: robots.txt honoured, an identifying User-Agent, at most 4 requests per site |
| A broken or swapped map download | https only, redirects included (an http address in a redirect is asked for over https); the file must match the `.md5` published beside it and be readable by pyosmium before it replaces the copy; at most 4 GB; a failed refresh keeps the old copy |

## Decisions

The reasoning behind the main choices, with the alternatives, is in
[docs/DECISIONS.md](docs/DECISIONS.md).

## Extension recipes

- **Another domain**: a new file in `src/lead_radar/profiles/` (who, ideal customer, map tags,
  pitches, scoring), then set `profile` in the workflow's Config node. `recruiting-agency.yaml`
  is a second domain built this way.
- **Another city**: `area_relation_id` in the workflow's Config node, the number in
  `openstreetmap.org/relation/<id>` (Kyiv 421866, Lviv 2032280). A city outside Ukraine also
  needs `LEAD_RADAR_MAP_URL`: the Geofabrik extract that contains it.
- **Another lead source** (a CSV upload, a job board with an API that allows it): a branch in
  n8n that maps its records to the candidate shape (`contracts.Candidate`) and posts them to
  `/api/v1/qualify`. The service does not change.
- **Another CRM** (EspoCRM, HubSpot): replace the "Upsert to Airtable" node; the records come
  from one Code node.
- **Another model**: `LEAD_RADAR_OPENAI_MODEL` or `LEAD_RADAR_OLLAMA_MODEL`; another provider
  is a class in `llm.py` with an `assess` method, chosen in `wiring.py`. Run `lead-radar eval`
  and `lead-radar labels eval` before and after. The reviewer is chosen the same way, with
  `LEAD_RADAR_REVIEWER_OPENAI_MODEL`.
- **Another outcome** (a stage such as *Won*): add it to `lessons.LEAD_STAGES` or
  `NOT_LEAD_STAGES`, to the Stage choices in `airtable.LEAD_FIELDS`, and to the formula of the
  *Outcomes from Airtable* node; `tests/test_n8n_files.py` checks that the three agree.
- **A new signal** (an online booking widget, a job board link): a field in
  `contracts.Signals`, its detection in `signals.read_signals`, and if it should move the score,
  a weight in the profile's `scoring`.
- **Outreach**: deliberately not here. A person sends the first message; an email step would
  belong in n8n after a person sets the Airtable stage.
