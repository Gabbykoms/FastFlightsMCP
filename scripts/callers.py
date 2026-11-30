"""Add, remove and list the callers of the hosted FastFlightsMCP server.

The callers live in one Secret Manager secret (a JSON object of name -> token hash, the value of
FASTFLIGHTS_CALLER_TOKENS). Editing it by hand means replacing the whole list in one command, so one slip
locks everyone else out. This script reads the current list, changes ONE entry, asks first, writes the new
list and restarts the Cloud Run service so it takes effect.

    PYTHONPATH=src python3 scripts/callers.py list
    PYTHONPATH=src python3 scripts/callers.py add NAME        # prints NAME's token once
    PYTHONPATH=src python3 scripts/callers.py remove NAME

Only hashes are stored; the token is shown once on screen and is never sent to gcloud, logged or saved.
A restart resets the service's in-memory request counts.
"""
import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    from fastflights_mcp import auth
except ImportError:                                     # run from a checkout without installing it
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from fastflights_mcp import auth

DEFAULT_PROJECT = "fastflights-mcp"
DEFAULT_SERVICE = "fastflights"
DEFAULT_REGION = "us-east1"
DEFAULT_SECRET = "fastflights-caller-tokens"


class _Usage(Exception):
    pass


class _Failure(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise _Usage(message)


def gcloud(args, stdin=None):
    done = subprocess.run(["gcloud", *args], input=stdin, capture_output=True, text=True)
    return done.returncode, done.stdout, done.stderr


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--project", default=DEFAULT_PROJECT)
    common.add_argument("--service", default=DEFAULT_SERVICE)
    common.add_argument("--region", default=DEFAULT_REGION)
    common.add_argument("--secret", default=DEFAULT_SECRET)
    parser = _Parser(description="Add, remove and list hosted-server callers.")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    commands.add_parser("list", parents=[common], help="names of the current callers")
    for name, help_text in (("add", "make a token for NAME and add it"), ("remove", "take NAME out")):
        sub = commands.add_parser(name, parents=[common], help=help_text)
        sub.add_argument("name")
        sub.add_argument("--yes", action="store_true", help="do not ask first")
    return parser


def _check_name(name: str) -> None:
    auth.load_callers({auth.CALLER_TOKENS_VARIABLE: json.dumps({name: auth.hash_token("x")})})


def _first_line(text: str) -> str:
    return (text.strip().splitlines() or ["no details"])[0]


def _read(args, runner) -> dict[str, str]:
    code, stdout, stderr = runner(["secrets", "versions", "access", "latest",
                                   f"--secret={args.secret}", f"--project={args.project}"])
    if code != 0:
        raise _Failure(f"could not read the secret {args.secret}: {_first_line(stderr)}")
    try:
        return auth.load_callers({auth.CALLER_TOKENS_VARIABLE: stdout})
    except ValueError as problem:
        raise _Failure(f"the current list does not load ({problem}); nothing was changed") from None


def _write(args, runner, callers: dict[str, str]) -> None:
    code, _, stderr = runner(["secrets", "versions", "add", args.secret, "--data-file=-",
                              f"--project={args.project}"], stdin=json.dumps(callers))
    if code != 0:
        raise _Failure(f"could not write the secret {args.secret}: {_first_line(stderr)}; nothing was changed")


def _restart(args, runner, now) -> tuple[list[str], str | None]:
    command = ["run", "services", "update", args.service, f"--region={args.region}",
               f"--project={args.project}", "--revision-suffix=callers-" + now().strftime("%Y%m%d-%H%M%S")]
    code, _, stderr = runner(command)
    return command, None if code == 0 else _first_line(stderr)


def _confirm(args, ask, question: str) -> None:
    if args.yes:
        return
    if ask(question).strip().lower() not in ("y", "yes"):
        raise _Failure("cancelled; nothing was changed")


def _finish(say, args, command, problem) -> int:
    if problem is None:
        say(f"Restarted {args.service}; the new list is in effect.")
        return 0
    say(f"The list was updated, but the restart failed: {problem}. Restart it with: gcloud {' '.join(command)}")
    return 1


def _list(args, runner, ask, say, now) -> int:
    say("\n".join(sorted(_read(args, runner))))
    return 0


def _add(args, runner, ask, say, now) -> int:
    callers = _read(args, runner)
    if args.name in callers:
        raise _Failure(f"{args.name} already exists; remove it first to give them a new token")
    token = auth.generate_token()
    new = {**callers, args.name: auth.hash_token(token)}
    _confirm(args, ask, f"Add {args.name}? There will be {len(new)} callers. [y/N] ")
    _write(args, runner, new)
    command, problem = _restart(args, runner, now)
    say(f"Token for {args.name} (shown once: give it to them privately and never commit it):\n{token}")
    return _finish(say, args, command, problem)


def _remove(args, runner, ask, say, now) -> int:
    callers = _read(args, runner)
    if args.name not in callers:
        raise _Failure(f"{args.name} is not a caller")
    if len(callers) == 1:
        raise _Failure(f"{args.name} is the last caller; the server cannot start without one")
    new = {name: value for name, value in callers.items() if name != args.name}
    _confirm(args, ask, f"Remove {args.name}? There will be {len(new)} callers. [y/N] ")
    _write(args, runner, new)
    command, problem = _restart(args, runner, now)
    return _finish(say, args, command, problem)


_COMMANDS = {"list": _list, "add": _add, "remove": _remove}


def main(argv=None, *, runner=None, ask=input, out=sys.stdout, now=None) -> int:
    runner = runner or gcloud
    now = now or (lambda: datetime.now(timezone.utc))

    def say(text: str) -> None:
        print(text, file=out)

    try:
        args = _parser().parse_args(sys.argv[1:] if argv is None else argv)
        if args.command != "list":
            try:
                _check_name(args.name)
            except ValueError as problem:
                raise _Usage(str(problem)) from None
    except _Usage as problem:
        say(f"error: {problem}")
        return 2
    try:
        return _COMMANDS[args.command](args, runner, ask, say, now)
    except _Failure as failure:
        say(f"error: {failure}")
        return 1
    except OSError as problem:
        say(f"error: could not run gcloud: {problem}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
