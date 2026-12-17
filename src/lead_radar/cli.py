"""The `lead-radar` command. It parses arguments and calls functions that live elsewhere."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from lead_radar import __version__
from lead_radar.airtable import AirtableError, airtable_client, setup_table
from lead_radar.config import (
    ENV_FILE,
    PROJECT_ROOT,
    ConfigError,
    Settings,
    load_profiles,
    load_settings,
    make_env,
    read_environment,
)
from lead_radar.contracts import (
    Candidate,
    FirmsResponse,
    Profile,
    QualifyRequest,
    QualifyResponse,
    RunReview,
)
from lead_radar.evaluation import CASES_FILE, format_report, load_cases, run_eval, save_report
from lead_radar.labelling import (
    LabelsError,
    eval_labels,
    export_sheet,
    import_sheet,
    report_labels,
)
from lead_radar.labels import SheetError
from lead_radar.n8n import write_setup_files
from lead_radar.osm import AreaError
from lead_radar.osm_extract import MapError
from lead_radar.qualify import WebsiteError, parse_website
from lead_radar.review import compare_runs, format_review
from lead_radar.service import UnknownProfileError
from lead_radar.signals import site_key
from lead_radar.store import SqliteStore
from lead_radar.wiring import doctor, open_firm_finder, open_qualifier

MODELS = ("openai", "ollama", "baseline")
if TYPE_CHECKING:  # what add_subparsers returns; typeshed alone makes it generic
    _Commands = argparse._SubParsersAction[argparse.ArgumentParser]


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    handler: Callable[[argparse.Namespace], int] = args.handler
    try:
        return handler(args)
    except (
        ConfigError, AirtableError, WebsiteError, MapError, AreaError, SheetError,
        UnknownProfileError,
    ) as error:  # fmt: skip
        print(f"lead-radar: {error}", file=sys.stderr)
        return 2
    except LabelsError as error:
        print(f"lead-radar: {error}", file=sys.stderr)
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lead-radar", description=__doc__)
    parser.add_argument("--version", action="version", version=f"lead-radar {__version__}")
    commands = parser.add_subparsers(required=True, metavar="command")

    serve = commands.add_parser("serve", help="run the HTTP API for n8n")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=_port, default=8000)
    serve.set_defaults(handler=_serve)

    firms = commands.add_parser(
        "firms", help="the firms of a profile in an area, from the map file, no n8n"
    )
    firms.add_argument(
        "--area", type=_positive, required=True,
        help="the OpenStreetMap relation id of the area: 421866 is Kyiv, 2032280 is Lviv",
    )  # fmt: skip
    firms.add_argument("--label", help="the city of firms that have none on the map")
    firms.add_argument("--profile", default="automation-agency")
    firms.add_argument(
        "--json", action="store_true", help="print the firms as JSON, the input of `qualify`"
    )
    firms.set_defaults(handler=_firms)

    qualify = commands.add_parser("qualify", help="qualify candidates from a JSON file, no n8n")
    qualify.add_argument("--input", type=Path, required=True, help="a JSON list of candidates")
    qualify.add_argument("--profile", default="automation-agency")
    qualify.add_argument("--model", choices=MODELS, help="instead of LEAD_RADAR_MODEL")
    qualify.add_argument("--json", action="store_true", help="print the full answer as JSON")
    qualify.set_defaults(handler=_qualify)

    evaluate = commands.add_parser("eval", help="run the eval cases on the saved websites")
    evaluate.add_argument("--model", choices=MODELS, help="instead of LEAD_RADAR_MODEL")
    evaluate.add_argument("--set", choices=("dev", "test", "all"), default="dev")
    evaluate.add_argument("--trials", type=_positive, default=1)
    evaluate.add_argument("--cases", type=Path, default=CASES_FILE)
    evaluate.set_defaults(handler=_eval)

    _add_dnc(commands)
    _add_run_commands(commands)
    _add_label_commands(commands)
    commands.add_parser("doctor", help="check settings, model, database").set_defaults(
        handler=_doctor
    )
    commands.add_parser("make-env", help="create .env and fill its generated secrets").set_defaults(
        handler=_make_env
    )

    airtable = commands.add_parser("airtable-setup", help="create the Leads table in Airtable")
    airtable.add_argument("--base", help="base id (app...); default AIRTABLE_BASE_ID")
    airtable.add_argument("--table", help="table name; default AIRTABLE_TABLE or Leads")
    airtable.set_defaults(handler=_airtable_setup)

    files = commands.add_parser("n8n-files", help="write n8n's credentials and workflows")
    files.add_argument("--output", type=Path, required=True)
    files.add_argument(
        "--set", action="append", default=[], metavar="FIELD=VALUE", type=_assignment,
        help="set a Config-node field, for example lead_radar_url=http://localhost:8000",
    )  # fmt: skip
    files.set_defaults(handler=_n8n_files)
    return parser


def _add_dnc(commands: _Commands) -> None:
    dnc = commands.add_parser("dnc", help="the do-not-contact list")
    dnc_commands = dnc.add_subparsers(required=True, metavar="action")
    dnc_add = dnc_commands.add_parser("add", help="never check or list this site again")
    dnc_add.add_argument("site", help="a domain or website address")
    dnc_add.add_argument("--note", default="")
    dnc_add.set_defaults(handler=_dnc_add)
    dnc_remove = dnc_commands.add_parser("remove", help="take a site off the list")
    dnc_remove.add_argument("site")
    dnc_remove.set_defaults(handler=_dnc_remove)
    dnc_commands.add_parser("list", help="show the list").set_defaults(handler=_dnc_list)


def _add_run_commands(commands: _Commands) -> None:
    review = commands.add_parser(
        "review", help="every decision of a run, with the model's own fit and the cost"
    )
    review.add_argument(
        "--run", dest="run_id", default=None, help="a run id; the latest by default"
    )
    review.set_defaults(handler=_review)

    compare = commands.add_parser(
        "compare", help="what changed between two runs of the same firms: decisions, grades, scores"
    )
    compare.add_argument(
        "runs",
        nargs="*",
        metavar="RUN",
        help="the older run id, then the newer; the latest two by default",
    )
    compare.set_defaults(handler=_compare)

    recheck = commands.add_parser(
        "recheck", help="check the stored firms again on the next run, keeping their history"
    )
    recheck.add_argument("--profile", help="only this profile's firms")
    recheck.set_defaults(handler=_recheck)


def _add_label_commands(commands: _Commands) -> None:
    labels = commands.add_parser(
        "labels", help="label real firms and score the decisions against your labels"
    )
    actions = labels.add_subparsers(required=True, metavar="action")
    export = actions.add_parser(
        "export", help="a CSV sheet of a run's firms to label; it does not show the decisions"
    )
    export.add_argument("--run", dest="run_id", help="a run id; the latest by default")
    export.add_argument("--output", type=Path, help="a file; standard output by default")
    export.set_defaults(handler=_labels_export)
    import_ = actions.add_parser("import", help="read a labelled sheet back")
    import_.add_argument("file", nargs="?", type=Path, help="the sheet; standard input by default")
    import_.set_defaults(handler=_labels_import)
    report = actions.add_parser(
        "report", help="the decisions already made, against your labels; no model calls"
    )
    report.add_argument(
        "--run", dest="run_id", help="this run's decisions, not those of each label's own run"
    )
    report.set_defaults(handler=_labels_report)
    evaluate = actions.add_parser(
        "eval", help="ask the model again about the labelled firms, on their saved pages"
    )
    evaluate.add_argument("--model", choices=MODELS, help="instead of LEAD_RADAR_MODEL")
    evaluate.add_argument("--trials", type=_positive, default=1)
    evaluate.set_defaults(handler=_labels_eval)


def _port(value: str) -> int:
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("a port is 1 to 65535")
    return port


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _assignment(value: str) -> tuple[str, str]:
    name, sep, text = value.partition("=")
    if not sep or not name.strip():
        raise argparse.ArgumentTypeError("expected FIELD=VALUE")
    return name.strip(), text.strip()


def _settings() -> Settings:
    settings = load_settings()
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    if settings.log_level != "DEBUG":
        # httpx logs every request at INFO, which buries a command's own output.
        for name in ("httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.WARNING)
    return settings


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    from lead_radar.api import create_app

    settings = _settings()
    logging.getLogger(__name__).info("lead-radar %s starting", __version__)
    uvicorn.run(create_app(settings), host=args.host, port=args.port, log_level="warning")
    return 0


def _firms(args: argparse.Namespace) -> int:
    settings = _settings()
    profiles = load_profiles(settings.profiles_dir)
    if args.profile not in profiles:
        raise ConfigError(f"no profile named {args.profile!r}; there are {', '.join(profiles)}")
    response = asyncio.run(_find_firms(settings, profiles[args.profile], args.area, args.label))
    if args.json:
        rows = [c.model_dump(mode="json", exclude_none=True) for c in response.candidates]
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    print(_format_firms(response))
    return 0


async def _find_firms(
    settings: Settings, profile: Profile, relation_id: int, label: str | None
) -> FirmsResponse:
    async with open_firm_finder(settings) as finder:
        return await finder.find(profile, relation_id, label)


def _format_firms(response: FirmsResponse) -> str:
    area = response.area_name or "the area"
    data = response.map.data_time
    when = f"map data of {data:%Y-%m-%d %H:%M} UTC" if data else "map data of an unknown date"
    lines = [
        f"{len(response.candidates)} firms in {area} (relation {response.area_relation_id}), "
        f"{when}, downloaded {response.map.downloaded_at:%Y-%m-%d}"
    ]
    lines += [f"{firm.category:22} {firm.name} | {firm.website}" for firm in response.candidates]
    return "\n".join(lines)


def _qualify(args: argparse.Namespace) -> int:
    settings = _settings()
    try:
        raw = json.loads(args.input.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ConfigError(f"{args.input}: {error}") from error
    candidates = [Candidate.model_validate(item) for item in raw]
    run_id = f"cli-{datetime.now(tz=UTC):%Y%m%dT%H%M%S}"
    responses = asyncio.run(_qualify_all(settings, args, run_id, candidates))
    if args.json:
        print(
            json.dumps([r.model_dump(mode="json") for r in responses], ensure_ascii=False, indent=2)
        )
        return 0
    for result in (result for response in responses for result in response.results):
        score = "" if result.score is None else str(result.score)
        print(
            f"{result.status:9} {score:>3} {result.priority or '-'}  {result.name}: {result.reason}"
        )
    return 0


async def _qualify_all(
    settings: Settings, args: argparse.Namespace, run_id: str, candidates: list[Candidate]
) -> list[QualifyResponse]:
    responses: list[QualifyResponse] = []
    async with open_qualifier(settings, model_kind=args.model) as qualifier:
        for start in range(0, len(candidates), 25):
            request = QualifyRequest(
                profile=args.profile, run_id=run_id, candidates=candidates[start : start + 25]
            )
            responses.append(await qualifier.qualify(request))
    return responses


def _eval(args: argparse.Namespace) -> int:
    settings = _settings()
    cases = [case for case in load_cases(args.cases) if args.set in {"all", case.set}]
    report = asyncio.run(
        run_eval(settings, cases, model_kind=args.model or settings.model, trials=args.trials)
    )
    print(format_report(report))
    print(f"report: {save_report(report)}")
    return 0 if report.passed == report.total else 1


def _site_key_of(site: str) -> str:
    return site_key(parse_website(site))


def _dnc_add(args: argparse.Namespace) -> int:
    settings = _settings()
    key = _site_key_of(args.site)
    store = SqliteStore.open(settings.db_path)
    try:
        deleted = store.suppress(key, note=args.note, now=datetime.now(tz=UTC))
    finally:
        store.close()
    print(f"{key} is on the do-not-contact list; {deleted} stored check(s) deleted")
    print("If the firm is in Airtable, delete its row there too.")
    return 0


def _dnc_remove(args: argparse.Namespace) -> int:
    settings = _settings()
    key = _site_key_of(args.site)
    store = SqliteStore.open(settings.db_path)
    try:
        removed = store.unsuppress(key)
    finally:
        store.close()
    print(f"{key} {'removed from' if removed else 'was not on'} the do-not-contact list")
    return 0


def _dnc_list(args: argparse.Namespace) -> int:
    del args
    settings = _settings()
    store = SqliteStore.open(settings.db_path)
    try:
        entries = store.suppressed()
    finally:
        store.close()
    for entry in entries:
        print(f"{entry.key}  added {entry.added_at:%Y-%m-%d}  {entry.note}")
    print(f"{len(entries)} site(s)")
    return 0


def _review(args: argparse.Namespace) -> int:
    settings = _settings()
    store = SqliteStore.open(settings.db_path)
    try:
        review = store.run_review(args.run_id)
    finally:
        store.close()
    if review is None:
        if args.run_id:
            problem = f"run {args.run_id} checked no firms"
        else:
            problem = "no firm has been checked yet: run the Lead radar workflow in n8n first"
        print(f"lead-radar: {problem} ({settings.db_path})", file=sys.stderr)
        return 1
    print(format_review(review))
    return 0


def _compare(args: argparse.Namespace) -> int:
    if len(args.runs) not in (0, 2):
        print(
            "lead-radar: name two runs, the older first, or none for the latest two",
            file=sys.stderr,
        )
        return 2
    settings = _settings()
    store = SqliteStore.open(settings.db_path)
    try:
        run_ids = list(args.runs) or store.latest_runs(2)[::-1]
        reviews = [store.run_review(run_id) for run_id in run_ids]
    finally:
        store.close()
    if len(run_ids) < 2:
        print(f"lead-radar: fewer than two runs are stored ({settings.db_path})", file=sys.stderr)
        return 1
    match reviews:
        case [RunReview() as old, RunReview() as new]:
            print(compare_runs(old, new))
            return 0
    missing = next(run_id for run_id, review in zip(run_ids, reviews, strict=True) if not review)
    print(f"lead-radar: run {missing} checked no firms", file=sys.stderr)
    return 1


def _recheck(args: argparse.Namespace) -> int:
    settings = _settings()
    store = SqliteStore.open(settings.db_path)
    try:
        due = store.make_due(now=datetime.now(tz=UTC), profile=args.profile)
    finally:
        store.close()
    whose = f"of {args.profile} " if args.profile else ""
    print(f"{due} stored firm(s) {whose}will be checked again on the next run")
    return 0


def _fail(problem: str) -> int:
    print(f"lead-radar: {problem}", file=sys.stderr)
    return 1


def _labels_export(args: argparse.Namespace) -> int:
    settings = _settings()
    with closing(SqliteStore.open(settings.db_path)) as store:
        sheet = export_sheet(store, args.run_id, load_profiles(settings.profiles_dir))
    if args.output is None:
        sys.stdout.buffer.write(sheet.data)
        sys.stdout.flush()
    else:
        try:
            args.output.write_bytes(sheet.data)
        except OSError as error:
            return _fail(f"{args.output}: {error.strerror}")
    print(sheet.guide, file=sys.stderr)  # standard output may be the sheet
    return 0


def _labels_import(args: argparse.Namespace) -> int:
    settings = _settings()
    try:
        data = args.file.read_bytes() if args.file else sys.stdin.buffer.read()
    except OSError as error:
        raise SheetError(f"{args.file}: {error.strerror}") from error
    with closing(SqliteStore.open(settings.db_path)) as store:
        print(import_sheet(store, data, now=datetime.now(tz=UTC)))
    return 0


def _labels_report(args: argparse.Namespace) -> int:
    settings = _settings()
    with closing(SqliteStore.open(settings.db_path)) as store:
        print(report_labels(store, args.run_id))
    return 0


def _labels_eval(args: argparse.Namespace) -> int:
    settings = _settings()
    model_kind = args.model or settings.model
    with closing(SqliteStore.open(settings.db_path)) as store:
        text = asyncio.run(eval_labels(settings, store, model_kind=model_kind, trials=args.trials))
    print(text)
    return 0


def _doctor(args: argparse.Namespace) -> int:
    del args
    settings = _settings()
    print(f"lead-radar {__version__}, model setting: {settings.model}")
    checks = asyncio.run(doctor(settings))
    for ok, line in checks:
        print(f"{'ok  ' if ok else 'FAIL'} {line}")
    return 0 if all(ok for ok, _ in checks) else 1


def _make_env(args: argparse.Namespace) -> int:
    del args
    filled = make_env(ENV_FILE, PROJECT_ROOT / ".env.example")
    print(f"{ENV_FILE}: {'filled ' + ', '.join(filled) if filled else 'nothing to fill'}")
    print("Add OPENAI_API_KEY, AIRTABLE_TOKEN and AIRTABLE_BASE_ID by hand.")
    return 0


def _airtable_setup(args: argparse.Namespace) -> int:
    environ = read_environment()
    token = environ.get("AIRTABLE_TOKEN", "").strip()
    if not token:
        raise ConfigError("AIRTABLE_TOKEN is not set (see .env.example)")
    base = args.base or environ.get("AIRTABLE_BASE_ID", "").strip()
    table = args.table or environ.get("AIRTABLE_TABLE", "").strip() or "Leads"

    async def run() -> None:
        async with airtable_client(token) as http:
            report = await setup_table(http, base_id=base, table=table)
        action = "created" if report.created_table else "already there"
        print(
            f"table {table!r}: {action}; fields added: {', '.join(report.added_fields) or 'none'}"
        )
        for problem in report.wrong_types:
            print(f"fix by hand: {problem}")

    asyncio.run(run())
    return 0


def _n8n_files(args: argparse.Namespace) -> int:
    written = write_setup_files(args.output, read_environment(), dict(args.set))
    print(
        f"wrote {len(written)} file(s) to {args.output}; it holds secrets, delete it after import"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
