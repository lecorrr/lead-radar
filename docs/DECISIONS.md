# Decisions

The brief was one sentence: build an automation that finds clients in a domain of your choice,
with no manual work. These are the choices that turned it into this project, with what was
considered and why it lost.

## 1. The domain: an AI automation agency, looking for document-heavy firms

**Chosen:** leads for an agency that automates back-office work, among professional-services
firms (accounting, audit, tax, legal, insurance, logistics and customs, real estate).

**Why:** these firms run on documents and client requests, which is exactly the work such an
agency replaces, and their own websites say so: "send us your primary documents by email",
"we prepare 120 VAT returns a month", "we are hiring a declarant". A good lead needs a reason
that can be shown, and here the reason is on the firm's own site. They are also big enough to
pay for a project, unlike a one-person practice, which the profile rejects.

**Considered:** recruiting (companies hiring now) and marketing (local businesses with a weak
online presence). Both fit the same engine, so the domain became a profile file instead of
code: `recruiting-agency.yaml` is the second domain, with a careers page as a required signal.

## 2. Where the firms come from: OpenStreetMap

**Chosen:** OpenStreetMap, read from Geofabrik's daily extract of Ukraine (887 MB), which the
service downloads about once a week and filters itself: the profile's `office=*` tags, a
website, and inside the area's boundary.

**Why:** it is open data that may be used commercially with attribution, it carries websites,
phones and addresses, and it costs nothing. Reading a file needs no one else's server at run
time, so a run, or a demo, cannot fail because a query server is busy.

**How it got here: Overpass first.** The first version asked an Overpass server, the usual way
to query OpenStreetMap, from n8n. The first live run worked; the next two showed why that
cannot carry a weekly job in late 2026:

- The main server, overpass-api.de, is for the OpenStreetMap community: manual queries and
  scripts that check the map. Its policy says use in commercial apps is against it in nearly
  all cases, and finding clients for an agency is commercial. It is also overloaded: it often
  answers 502 "at capacity", and its error page sends automated users to their own instance.
  The second run stopped there, three tries in ten seconds.
- private.coffee's server allows any project, but its data is months behind (reports from
  October and November 2026 put it in May), it is slow, and the third run got three answers
  that were not JSON.

**Considered, then:**

| Option | Why not |
|---|---|
| Our own Overpass server in Docker | a long first build and gigabytes of database, kept running for one query a week |
| A paid Overpass server with a free tier (Overpass.ch, MapLark) | a sign-up and a key for everyone who runs the project, and still someone else's server at run time |
| Staying on private.coffee with retries | months-old data, and runs that keep failing |
| osmium-tool, the command line program | the same work with a system package to install; pyosmium comes with the Python lock file |

**Trade-off:** the weekly refresh downloads 887 MB, which took 22 min 47 s the first time
(0.65 MB/s), and the copy is up to a week old (the file itself is a day old
when downloaded). Geofabrik asks for reasonable use; once a week is.

**Rejected, after reading their terms:**

| Source | Why not |
|---|---|
| LinkedIn | its user agreement forbids scraping |
| Google Maps scraping | Google's terms forbid it |
| Google Places API | allowed, but its terms limit storing the data, and a lead list is stored data |
| Adzuna jobs API | its terms make any contact with an advertiser a breach |
| Jooble jobs API | the key is meant for showing jobs on your own site, with a small quota |
| work.ua, robota.ua | work.ua has no API; robota.ua's site endpoints answer without a key, but no published terms allow reusing them |

**Trade-off:** OpenStreetMap misses firms, and Ukrainian cities are mapped unevenly. Each run
reports how many firms it found, and a new source is a new n8n branch that maps its records to
the same candidate shape; the service does not change.

## 3. n8n does the plumbing, Python does the judging

**Chosen:** n8n schedules the run, asks the service for the area's firms, sends them to be
judged in batches, writes Airtable and sends Telegram. A FastAPI service reads the map file
and the websites, calls the model and decides.

**Why:** the parts that talk to other systems are where n8n is strongest and easiest to see
and change: a new source or a different CRM is a node. The judgement (the prompt, the checks
on the answer, the scoring, the do-not-contact list, the traces) needs tests and an eval, which
is far easier in Python. The two meet in one small, typed API.

Reading the map moved into the service when Overpass gave way to a map file: an 887 MB file
needs a library, a cache and tests, which a Code node cannot give.

**Considered:** everything in n8n (the checks would live in Code nodes, hard to test and
version); everything in Python (loses n8n's visual runs, retries and integrations).

## 4. A fixed pipeline with a few model calls per firm, not an agent

**Chosen:** a fixed pipeline that asks the model three times per firm, at once, with a strict
JSON schema. Each answer is checked and scored on its own, the firm's decision comes from all
three, and a grade changes only when the score is clearly past its line.

**Why:** the steps are known in advance (read, extract, judge), so an agent would add cost,
time and ways to fail without adding judgement. Rules handle what rules can (contacts, careers
page, chain, category); the model handles what they cannot (does this firm fit, why, what to
offer, how to open). The rules alone are kept as a baseline the model has to beat in the eval.

**Why three calls:** until 0.2.4 it was one call. Three runs of the same 40 Kyiv firms showed
that one answer is a noisy judge: between the last two, 2 of the 28 firms the model judged
changed decision and 5 of the 17 that qualified both times changed grade; one firm was turned
down, then B 70, then turned down again, and one score moved 20 points. Three calls cost
$0.0016 a firm (measured: $0.044 for the 28 firms a run judges), and since they run together
a run of 40 firms took 38 to 41 seconds instead of 34 to 38.

**What three answers alone did (0.3.0).** 0.3.0 kept the answer with the middle fit. Two runs
of the same firms on 9 December changed 2 decisions and 6 grades, no better than one answer.
The 196 stored answers of three runs showed why:

- 25 of the 28 websites gave the model exactly the same text on every run (the same number of
  input tokens in every call), so the moves came from the model. A firm's three answers differed by 5 points
  in the middle case and by up to 18.
- The middle answer was picked by its fit alone, but the decision also rests on its quotes and
  its size. One A lead was dropped because that answer quoted only two words, which never
  count as evidence, while the other two answers backed it. Size moves a score by −25 to +5,
  and only the kept answer's size counted.
- Several firms' scores sit on a grade line, where any noise moves the grade: one firm's three
  answers ranged from 74 to 84 around the A line at 80.
- Two sites switched between their Ukrainian and Russian versions from run to run, so the
  model read different text.

**The rule since 0.4.0:** each answer is checked and scored on its own; the firm's score is the
middle score (of two, the lower); most answers must hold, that is, find that the firm fits,
offer a pitch and back a reason with a quote; a firm graded before keeps its grade until the
score is `grade_margin` (5) points past that grade's band, as long as the profile's lines have
not moved since (the margin is for the model's noise, not for a deliberate change); websites
are asked for the profile's languages in order.

**How it was chosen:** by replaying the stored answers offline before writing the code. The
replay of 0.3.0's rule reproduced all 84 stored decisions, scores and grades, and the 2 and 6
changes `lead-radar compare` reported. Then, for 27 of the 28 firms (all but the site that
changed language between the two runs), every way of splitting a firm's seven answers into two
runs of three gives the changes to expect between two runs:

| Rule | Decisions changed | Grades changed |
|---|---|---|
| One answer | 1.2 | 6.5 |
| Three answers, the middle fit (0.3.0) | 0.6 | 5.9 |
| Three answers, the middle score, most must hold | 0.6 | 5.9 |
| The same with a 5-point margin before a grade changes (0.4.0) | 0.6 | 1.2 |
| One answer with the margin | 1.2 | 2.5 |

The margin does most of the work on grades: 4 points gave 2.0, 5 gave 1.2 and 6 gave 1.1, so
5, half a band, is where more margin stops paying. The middle score and the majority matter in
the rarer cases, like the dropped A lead, which the new rule keeps. Run through the new code,
the two 9 December runs would have differed in 1 decision and 2 grades instead of 2 and 6.
These numbers come from the same answers the rule was chosen on, so two new live runs were
the check. On 9 December they changed 1 decision and no grade, one grade being held by the
margin, and the scores moved 1 point in the middle case and 8 at most. The decision that
changed belongs to a firm the model cannot settle on: two of its three answers said it does
not fit in one run, and all three said it does in another. Asking sites for Ukrainian helped
one of the two sites that had switched language (doba.ua answered in Ukrainian on the last
run); msp.ua still answered in Russian, and the majority keeps its decision steady regardless.

**Considered:** more answers per firm (each costs as much again, and none helps a firm whose
score sits on a line); averaging the fits (a fit with no answer behind it); pooling a firm's
answers across runs while its website text is unchanged (needs a fingerprint of the text, and
the margin got most of the gain without it); asking the model narrower yes-or-no questions and
letting code add up the score (likely the real cure for a noisy 0 to 100 fit, but a new prompt
and a new eval); a lower sampling temperature (the service gives `gpt-6-luna` a reasoning
effort, not a temperature; Ollama already runs at 0 and is asked once); marking firms near a
line for a person (it shows the problem but leaves the grade as noisy).

## 5. The model proposes, code decides

- A reason stays only if its quote is on the site, compared after folding case, quotes and
  dashes. This turns "the model says" into "the site says".
- The pitch must be one the profile offers; the schema already restricts it.
- An opener with a link, an email, a phone number, a price or more than 400 characters is
  replaced with the profile's stock text, and the lead says so.
- The score is the model's fit, moved only by the profile's view of the firm's size and by
  whether the firm can be contacted, and the status comes from rules. The first version also
  added points for a careers page and a missing client portal; the first live run showed the
  model already weighs them, since they are in its prompt, and 15 of 18 leads came out A.
  Each fact now counts once.
- Website text is marked as data, text hidden by the markup is removed, and an injection case
  is in the eval. An answer that fails the schema is retried once with the reason.

**OpenAI by default** (`gpt-6-luna`: cheap, and a provider many agencies already use), **Ollama**
for a free run where nothing leaves the machine, and the **rules baseline** for the eval.

## 6. Airtable as the CRM

**Chosen:** Airtable, written by n8n with an upsert on the site's domain.

**Why:** it is where an agency's sales team can sort, filter and share leads without a
developer, a read-only view can be shared with anyone, and the free plan is enough (1,000
records and 1,000 API calls a month; ten records per call). The workflow never writes *Stage*,
so a firm found again keeps the stage a person gave it. A lead that no longer qualifies is not
deleted, since a person may already be talking to the firm: its priority, pitch and opener
are cleared and *Why* gives the reason and date.

**Considered:** EspoCRM, which an earlier project of mine runs; swapping is one node.

## 7. Small synchronous batches instead of a queue

**Chosen:** n8n sends 8 firms per request; the service works them concurrently (4 at a time,
90 s each at most) and answers with the results.

**Why:** a weekly run of 40 firms takes a few minutes, and the request stays well inside n8n's
timeout. A queue and a worker would add a database table, a loop and a second process for no
gain at this size. Retries are safe: a batch retried within the same run gets its stored answers
back instead of a second check.

**When to change:** past a few hundred firms per run, or with a much slower model, move the work
to a queue with a worker, as inbox-triage does, or let the service call n8n back through a
*Wait* node's resume URL.

## 8. Personal data: as little as works

Company-level data only. A personal email on a site or on the map is dropped; only role
mailboxes (info@, office@) are kept, with business phones. No names of people are stored.
Each lead carries its source and the date it was checked, a do-not-contact list blocks a site
and deletes what was stored about it, and nothing is sent automatically: a person sends the
first message, under the agency's legal basis.

## 9. Running it

- **n8n 2.50.7**, the version the workflows were run on end to end. n8n 3.x is the current
  stable line but ships only as a Docker image; moving is one variable (`N8N_VERSION`) after a
  look at the Migration Report.
- **SSRF protection** is on in n8n, with only the service's hostname allowed among private
  addresses. The service checks every website address itself, before each request and redirect.
- **Task runners**: n8n runs Code nodes in its internal runner. n8n now recommends the external
  runner (the `n8nio/runners` image beside n8n); it is a compose change for a production setup.
- **Ports**: only n8n's editor is published, on 127.0.0.1 and a port set in `.env`; the service
  has none, since n8n reaches it on Docker's network. The service runs as a non-root user on a
  read-only file system.

## 10. Measuring on real firms: a blind sheet and the pages kept

The eval's 17 cases were written for this project together with their sites, and the rules
pass all of them, so they show that the pipeline and its checks work, not how well the model
judges real firms. That needs real firms with a person's verdict, and two choices decide
whether those numbers can be trusted.

**The sheet is blind.** It shows a firm's name, website, category and city, and nothing the
service decided. A sheet with the decision beside an empty label column is faster to fill in,
but it asks the person to agree: the label would lean towards the decision it is meant to
check. The report shows the decisions after the import, with each disagreement and the model's
reason, which is when they help.

**The pages are kept, as HTML.** Websites change, and a site that answered last week may not
today, so a new model or prompt tried on the live sites would be judged on other inputs than
the old decision. Each run keeps what it read; the labelled-firm eval gives those pages back
through the service's own website port, and everything after the read runs as it does for
n8n. HTML rather than the extracted text keeps the signals and the text extraction under test
too. Compressed, a firm's pages take tens of kilobytes, so the last 5 runs are kept, plus
whatever a label points at.

**Considered:** labelling inside Airtable, where the leads already are. Airtable holds only the
qualified firms, so it could measure precision but never recall: a lead the service turned
down is never there to be labelled. A CSV opens in any spreadsheet and needs no account.

With about 40 labelled firms, a share has an interval 20 to 30 points wide. That is enough to
see a model that is badly wrong, and to find the firms worth reading, but not to prove a
small improvement; that takes more labels.

## 11. Learning from mistakes without labels

Labels from a person are the best reference, but filling in a sheet takes someone who knows the
agency's customers, and nobody may have the time. So the service finds its own references and
checks itself.

**Chosen:** three references, in order of trust: a person's label, the agency's outcome (the
Stage *Meeting* or *Not a fit* set in Airtable), and a second opinion from a stronger model that
judges the firm again, alone and at length, on the pages the decision was made from. The
mistakes against them become short lessons in the prompt.

**Why lessons and not fine-tuning:** a few hundred references a year are too few to train on,
and a lesson is a line a person can read, test and turn off. The prompt without lessons stays
exactly the old one, so every decision made without them is still comparable.

**Why the lessons are written by code:** a lesson goes into every future prompt, so text in it
is a stronger injection channel than a website read once. Each line is built from fixed facts
only: the profile's label for the kind of firm, the model's verdict, score and size, and what
the reference found. A website or a model's answer has no way into it.

**Why the test, and why "no worse":** a lesson drawn from a firm will always fix that firm, so
the firms are split in two halves by a hash of their key: lessons come from one, the test runs
on the other. On the handful of test firms a run has at first, a strict win would be luck either
way, and the lessons come from real mistakes, so a set that makes no more mistakes than the one
in use is used. With fewer than 5 test firms the set waits.

**Why review the unsure firms first:** they are where a decision is most likely wrong, and the
budget is 10 firms a run. A few firms drawn at random join them, since a confident decision can
be wrong too and the unsure ones alone would teach a lopsided picture.

**Considered:** having the reviewer write the lessons (a model's text in every prompt, and no way
to test that the text says what it means); asking the reviewer about every firm (ten times the
cost, for firms the model already agrees with itself on); using the agency's *Not interested* as
"not a lead" (a firm can be the right kind and still not buy this year).

**The limit:** nothing checks the reviewer. Until people set stages, its decisions are most of
the references, so the lessons teach the model to judge as the reviewer does. The test only
shows that a set does no harm against the references there are.

## 12. Left out on purpose

- **Sending messages.** The agency's reputation is at stake in a first message, so a person
  reads the reason and sends it. An email step would belong in n8n, after a person sets a stage.
- **Paid enrichment** (finding decision makers' names and emails): it is personal data with its
  own legal questions, and the role mailbox is enough for a first contact.
- **A web interface.** Airtable is the interface.
