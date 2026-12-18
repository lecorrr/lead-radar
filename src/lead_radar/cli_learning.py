"""The parts of the `lead-radar` command that check decisions and learn from them: the label sheet
(`labels`), the learning step (`learn`), the lessons it keeps (`lessons`) and why reasons were
dropped (`quotes`), and why the model's answers did not parse (`answers`). Each command parses its
arguments and calls functions that live elsewhere."""

from __future__ import annotations

import argparse
import asyncio
import html
import re
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from lead_radar.answer_report import format_answer_report, report_unparsed_answers
from lead_radar.cli_common import MODELS, command_settings, fail, positive
from lead_radar.config import load_profiles
from lead_radar.contracts import LearnRequest
from lead_radar.labelling import eval_labels, export_sheet, import_sheet, report_labels
from lead_radar.labels import SheetError
from lead_radar.learning_store import LearningStore
from lead_radar.lessons import format_lesson_sets
from lead_radar.quote_report import format_quote_report, report_dropped_quotes
from lead_radar.store import SqliteStore
from lead_radar.wiring import open_learner

if TYPE_CHECKING:  # what add_subparsers returns; typeshed alone makes it generic
    _Commands = argparse._SubParsersAction[argparse.ArgumentParser]

_TAG = re.compile(r"</?b>")


def add_commands(commands: _Commands) -> None:
    _add_labels(commands)
    learn = commands.add_parser(
        "learn", help="learn from a run's mistakes, as n8n asks after each run"
    )
    learn.add_argument("--run", dest="run_id", help="a run id; the latest by default")
    learn.add_argument("--profile", default="automation-agency")
    learn.add_argument(
        "--reviews", type=int, help="how many firms the reviewer may judge this time"
    )
    learn.set_defaults(handler=_learn)
    lessons = commands.add_parser("lessons", help="the lessons the model is shown, and their tests")
    lessons.add_argument("action", nargs="?", choices=("show", "off"), default="show")
    lessons.add_argument("--profile", default="automation-agency")
    lessons.set_defaults(handler=_lessons)
    quotes = commands.add_parser(
        "quotes", help="why a run's reasons were dropped: each quote beside the closest page text"
    )
    quotes.add_argument(
        "--run", dest="run_id", help="a run id; the latest run with saved pages by default"
    )
    quotes.set_defaults(handler=_quotes)
    answers = commands.add_parser(
        "answers", help="a run's answers that did not parse: why, and what each retry brought"
    )
    answers.add_argument(
        "--run", dest="run_id", help="a run id; the latest run the model answered in by default"
    )
    answers.set_defaults(handler=_answers)


def _add_labels(commands: _Commands) -> None:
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
    evaluate.add_argument("--trials", type=positive, default=1)
    evaluate.set_defaults(handler=_labels_eval)


def _labels_export(args: argparse.Namespace) -> int:
    settings = command_settings()
    with closing(SqliteStore.open(settings.db_path)) as store:
        sheet = export_sheet(store, args.run_id, load_profiles(settings.profiles_dir))
    if args.output is None:
        sys.stdout.buffer.write(sheet.data)
        sys.stdout.flush()
    else:
        try:
            args.output.write_bytes(sheet.data)
        except OSError as error:
            return fail(f"{args.output}: {error.strerror}")
    print(sheet.guide, file=sys.stderr)  # standard output may be the sheet
    return 0


def _labels_import(args: argparse.Namespace) -> int:
    settings = command_settings()
    try:
        data = args.file.read_bytes() if args.file else sys.stdin.buffer.read()
    except OSError as error:
        raise SheetError(f"{args.file}: {error.strerror}") from error
    with closing(SqliteStore.open(settings.db_path)) as store:
        print(import_sheet(store, data, now=datetime.now(tz=UTC)))
    return 0


def _labels_report(args: argparse.Namespace) -> int:
    settings = command_settings()
    with closing(SqliteStore.open(settings.db_path)) as store:
        print(report_labels(store, args.run_id))
    return 0


def _labels_eval(args: argparse.Namespace) -> int:
    settings = command_settings()
    model_kind = args.model or settings.model
    with closing(SqliteStore.open(settings.db_path)) as store:
        text = asyncio.run(eval_labels(settings, store, model_kind=model_kind, trials=args.trials))
    print(text)
    return 0


def _learn(args: argparse.Namespace) -> int:
    settings = command_settings()
    if args.reviews is not None:
        if args.reviews < 0:
            return fail("--reviews must be 0 or more")
        settings = settings.model_copy(update={"review_limit": args.reviews})
    run_id = args.run_id
    if run_id is None:
        with closing(SqliteStore.open(settings.db_path)) as store:
            run_id = next(iter(store.latest_runs(1)), None)
    if run_id is None:
        return fail("no run has stored a decision yet: run the Lead radar workflow first")
    request = LearnRequest(profile=args.profile, run_id=run_id)

    async def run() -> str:
        async with open_learner(settings) as learner:
            return (await learner.learn(request)).text

    print(html.unescape(_TAG.sub("", asyncio.run(run()))))
    return 0


def _lessons(args: argparse.Namespace) -> int:
    settings = command_settings()
    with closing(SqliteStore.open(settings.db_path)) as store:
        records = LearningStore(store)
        if args.action == "off":
            stopped = records.turn_off(args.profile)
            if stopped is None:
                return fail(f"no lessons are in use for {args.profile}")
            print(
                f"set {stopped.id} is off and will not be used again; the model gets no lessons "
                "until a new set is kept"
            )
            return 0
        print(format_lesson_sets(records.lesson_sets(args.profile)))
    return 0


def _quotes(args: argparse.Namespace) -> int:
    settings = command_settings()
    with closing(SqliteStore.open(settings.db_path)) as store:
        print(format_quote_report(report_dropped_quotes(store, args.run_id)))
    return 0


def _answers(args: argparse.Namespace) -> int:
    settings = command_settings()
    with closing(SqliteStore.open(settings.db_path)) as store:
        print(format_answer_report(report_unparsed_answers(store, args.run_id)))
    return 0
