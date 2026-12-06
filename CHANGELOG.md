# Changelog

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
