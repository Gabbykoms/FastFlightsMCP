"""Tests-first contract for the caller administration script, `scripts/callers.py`.

Giving someone access to the hosted server means editing the list of callers kept in Secret Manager and
restarting the service. Doing that by hand means replacing the whole list in one command, so one slip locks
everyone else out. This script does it as one safe step: it reads the current list, adds or removes ONE
entry, asks before changing anything, writes the new list and restarts the service.

The tests never touch Google Cloud: the script takes the function that runs `gcloud` as a parameter, and the
tests give it an in-memory stand-in for Secret Manager and Cloud Run.

Interface the implementation must provide (scripts/callers.py, imported from its file path)
-----------------------------------------------------------------------------------------
  DEFAULT_PROJECT = "fastflights-mcp"        DEFAULT_SERVICE = "fastflights"
  DEFAULT_REGION = "us-east1"                DEFAULT_SECRET = "fastflights-caller-tokens"
  gcloud(args, stdin=None) -> (returncode, stdout, stderr)
      The real runner: subprocess.run(["gcloud", *args], input=stdin, capture_output=True, text=True),
      never through a shell.
  main(argv=None, *, runner=None, ask=input, out=sys.stdout, now=<UTC clock>) -> int
      runner defaults to `gcloud`, looked up when main runs. Commands:
        list                names of the current callers, one per line, sorted (no hashes)
        add NAME            make a token for NAME and add its hash to the list
        remove NAME         take NAME out of the list
      Options for every command: --project --service --region --secret (the defaults above) and, for add
      and remove, --yes (do not ask). Exit 0 on success, 2 for a usage error or a bad name (before any
      gcloud call), 1 for anything that went wrong or was declined.
      The gcloud calls, with these exact arguments:
        read    ["secrets","versions","access","latest","--secret=S","--project=P"]
        write   ["secrets","versions","add","S","--data-file=-","--project=P"]    new JSON on stdin
        restart ["run","services","update","SERVICE","--region=R","--project=P","--revision-suffix=X"]
      where X is "callers-" plus the UTC time as YYYYMMDD-HHMMSS.
      Safety rules: the current list must load with fastflights_mcp.auth.load_callers (otherwise nothing is
      written); only the named entry changes; the question shows the name and how many callers there will be,
      and only "y" or "yes" (any case) goes ahead; the list is written before the restart; a token is printed
      once, after the list was written, and never appears in a gcloud argument or anywhere else; hashes are
      never printed; removing the last caller is refused.
"""
import importlib
import importlib.util
import io
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 30, 16, 30, 15, tzinfo=timezone.utc)
SUFFIX = "callers-20261130-163015"
ACCESS = ["secrets", "versions", "access", "latest", "--secret=fastflights-caller-tokens",
          "--project=fastflights-mcp"]
WRITE = ["secrets", "versions", "add", "fastflights-caller-tokens", "--data-file=-",
         "--project=fastflights-mcp"]
RESTART = ["run", "services", "update", "fastflights", "--region=us-east1", "--project=fastflights-mcp",
           f"--revision-suffix={SUFFIX}"]


@pytest.fixture(scope="module")
def script():
    path = ROOT / "scripts" / "callers.py"
    assert path.is_file(), "scripts/callers.py is missing"
    spec = importlib.util.spec_from_file_location("ffm_callers_script", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def auth():
    return importlib.import_module("fastflights_mcp.auth")


@pytest.fixture
def current(auth):
    return {"gabriel": auth.hash_token("ffm_gabriel-test-token"),
            "patrick": auth.hash_token("ffm_patrick-test-token")}


class FakeCloud:
    """Secret Manager and Cloud Run in memory, recording every gcloud call."""

    def __init__(self, secret):
        self.secret = secret if isinstance(secret, str) else json.dumps(secret)
        self.calls = []
        self.fail = set()

    def __call__(self, args, stdin=None):
        self.calls.append((list(args), stdin))
        if " ".join(args[:3]) in self.fail:
            # A failing read still hands back what it had: it must not be trusted.
            return 1, (self.secret if args[:2] == ["secrets", "versions"] and "access" in args else ""), \
                "ERROR: simulated failure"
        if args[:4] == ["secrets", "versions", "access", "latest"]:
            return 0, self.secret, ""
        if args[:3] == ["secrets", "versions", "add"]:
            self.secret = stdin
            return 0, "", ""
        if args[:3] == ["run", "services", "update"]:
            return 0, "", ""
        raise AssertionError(f"unexpected gcloud call: {args}")

    @property
    def argument_lists(self):
        return [args for args, _ in self.calls]

    @property
    def written(self):
        return [stdin for args, stdin in self.calls if args[:3] == ["secrets", "versions", "add"]]


class Result:
    def __init__(self, code, text, asked):
        self.code, self.text, self.asked = code, text, asked


def run(script, cloud, *argv, answers=("y",)):
    out, asked, replies = io.StringIO(), [], list(answers)

    def ask(prompt):
        asked.append(prompt)
        return replies.pop(0) if replies else ""

    code = script.main(list(argv), runner=cloud, ask=ask, out=out, now=lambda: NOW)
    return Result(code, out.getvalue(), asked)


def printed_token(text):
    words = [word for word in text.replace("\n", " ").split() if word.startswith("ffm_")]
    return words[0] if words else None


# --- the settings --------------------------------------------------------------------------

def test_the_defaults_are_this_deployment(script):
    assert (script.DEFAULT_PROJECT, script.DEFAULT_SERVICE, script.DEFAULT_REGION, script.DEFAULT_SECRET) == (
        "fastflights-mcp", "fastflights", "us-east1", "fastflights-caller-tokens")


def test_the_real_runner_calls_gcloud_without_a_shell(script, monkeypatch):
    seen = {}

    class Done:
        returncode, stdout, stderr = 3, "out", "err"

    def fake_run(command, **kwargs):
        seen["command"], seen["kwargs"] = command, kwargs
        return Done()

    monkeypatch.setattr(script.subprocess, "run", fake_run)
    assert script.gcloud(["secrets", "list"], stdin="data") == (3, "out", "err")
    assert seen["command"] == ["gcloud", "secrets", "list"]
    assert seen["kwargs"].get("input") == "data" and seen["kwargs"].get("text") is True
    assert seen["kwargs"].get("capture_output") is True and not seen["kwargs"].get("shell")


def test_main_uses_the_real_runner_unless_given_one(script, monkeypatch, current):
    cloud = FakeCloud(current)
    monkeypatch.setattr(script, "gcloud", cloud)
    out = io.StringIO()
    assert script.main(["list"], out=out) == 0
    assert cloud.argument_lists == [ACCESS]


def test_a_missing_gcloud_is_a_clear_error(script):
    def missing(args, stdin=None):
        raise FileNotFoundError("gcloud")

    out = io.StringIO()
    assert script.main(["list"], runner=missing, out=out, now=lambda: NOW) == 1
    assert "gcloud" in out.getvalue()


# --- usage ---------------------------------------------------------------------------------

@pytest.mark.parametrize("argv", [[], ["frobnicate"], ["add"], ["remove"], ["add", "a", "b"],
                                  ["list", "extra"], ["add", "--bogus", "x"]])
def test_a_usage_error_makes_no_gcloud_call(script, current, argv):
    cloud = FakeCloud(current)
    assert run(script, cloud, *argv).code == 2
    assert cloud.calls == []


@pytest.mark.parametrize("name", ["anonymous", "has space", "x" * 65, "a/b", "", "naïve"])
def test_a_bad_name_is_refused_before_any_gcloud_call(script, current, name):
    cloud = FakeCloud(current)
    result = run(script, cloud, "add", name)
    assert result.code == 2 and cloud.calls == [] and printed_token(result.text) is None


# --- list ----------------------------------------------------------------------------------

def test_list_shows_the_names_and_nothing_else(script, current):
    cloud = FakeCloud({"zed": current["gabriel"], "alice": current["patrick"]})
    result = run(script, cloud, "list")
    assert result.code == 0
    assert result.text.split() == ["alice", "zed"]
    assert "sha256" not in result.text
    assert cloud.argument_lists == [ACCESS]


def test_the_options_change_every_gcloud_call(script, current):
    cloud = FakeCloud(current)
    result = run(script, cloud, "add", "nadia", "--project", "p2", "--service", "s2", "--region", "r2",
                 "--secret", "sec2")
    assert result.code == 0
    assert cloud.argument_lists == [
        ["secrets", "versions", "access", "latest", "--secret=sec2", "--project=p2"],
        ["secrets", "versions", "add", "sec2", "--data-file=-", "--project=p2"],
        ["run", "services", "update", "s2", "--region=r2", "--project=p2", f"--revision-suffix={SUFFIX}"],
    ]


# --- add -----------------------------------------------------------------------------------

def test_add_writes_the_new_list_then_restarts(script, auth, current):
    cloud = FakeCloud(current)
    result = run(script, cloud, "add", "nadia")
    assert result.code == 0
    assert cloud.argument_lists == [ACCESS, WRITE, RESTART]
    written = json.loads(cloud.written[0])
    assert {name: written[name] for name in current} == current, "existing callers must not change"
    assert set(written) == {"gabriel", "patrick", "nadia"}
    token = printed_token(result.text)
    assert token and auth.Verifier(auth.load_callers({auth.CALLER_TOKENS_VARIABLE: cloud.written[0]})
                                   ).verify(token) == "nadia"


def test_the_token_is_printed_once_and_never_sent_anywhere_else(script, current):
    cloud = FakeCloud(current)
    result = run(script, cloud, "add", "nadia")
    token = printed_token(result.text)
    assert result.text.count(token) == 1
    for args, stdin in cloud.calls:
        assert token not in " ".join(args) and token not in (stdin or "")
        assert "sha256:" not in " ".join(args)
    assert "sha256" not in result.text


def test_the_question_names_the_caller_and_the_new_total(script, current):
    cloud = FakeCloud(current)
    result = run(script, cloud, "add", "nadia")
    assert len(result.asked) == 1
    assert "nadia" in result.asked[0] and "3" in result.asked[0]


@pytest.mark.parametrize("reply", ["y", "Y", "yes", "YES", "Yes", " y ", "yes "])
def test_these_replies_go_ahead(script, current, reply):
    assert run(script, FakeCloud(current), "add", "nadia", answers=(reply,)).code == 0


@pytest.mark.parametrize("reply", ["n", "", "no", "maybe", "yy", "ye", " "])
def test_anything_else_changes_nothing(script, current, reply):
    cloud = FakeCloud(current)
    result = run(script, cloud, "add", "nadia", answers=(reply,))
    assert result.code == 1
    assert cloud.written == [] and RESTART not in cloud.argument_lists
    assert printed_token(result.text) is None


def test_yes_skips_the_question(script, current):
    cloud = FakeCloud(current)
    result = run(script, cloud, "add", "nadia", "--yes", answers=())
    assert result.code == 0 and result.asked == [] and len(cloud.written) == 1


def test_an_existing_name_is_refused_and_nothing_changes(script, current):
    cloud = FakeCloud(current)
    result = run(script, cloud, "add", "patrick")
    assert result.code == 1 and "patrick" in result.text and "exist" in result.text
    assert cloud.written == [] and result.asked == [] and printed_token(result.text) is None
    assert cloud.argument_lists == [ACCESS]


def test_an_unreadable_secret_stops_everything(script, current):
    cloud = FakeCloud(current)
    cloud.fail = {"secrets versions access"}
    result = run(script, cloud, "add", "nadia")
    assert result.code == 1 and cloud.argument_lists == [ACCESS] and printed_token(result.text) is None


@pytest.mark.parametrize("secret", ["", "not json", "[]", "{}", '"text"', '{"a": "plain-token"}',
                                    '{"anonymous": "sha256:' + "a" * 64 + '"}'])
def test_a_secret_that_does_not_load_is_never_overwritten(script, secret):
    cloud = FakeCloud(secret)
    result = run(script, cloud, "add", "nadia")
    assert result.code == 1 and cloud.written == [] and RESTART not in cloud.argument_lists
    assert printed_token(result.text) is None


def test_a_failed_write_means_no_restart_and_no_token(script, current):
    cloud = FakeCloud(current)
    cloud.fail = {"secrets versions add"}
    result = run(script, cloud, "add", "nadia")
    assert result.code == 1 and RESTART not in cloud.argument_lists and printed_token(result.text) is None


def test_a_failed_restart_still_shows_the_token_because_the_list_changed(script, auth, current):
    cloud = FakeCloud(current)
    cloud.fail = {"run services update"}
    result = run(script, cloud, "add", "nadia")
    assert result.code == 1
    assert printed_token(result.text) and "restart" in result.text.lower()
    assert "nadia" in json.loads(cloud.secret)


# --- remove --------------------------------------------------------------------------------

def test_remove_writes_the_smaller_list_then_restarts(script, current):
    cloud = FakeCloud(current)
    result = run(script, cloud, "remove", "patrick")
    assert result.code == 0
    assert cloud.argument_lists == [ACCESS, WRITE, RESTART]
    assert json.loads(cloud.written[0]) == {"gabriel": current["gabriel"]}
    assert printed_token(result.text) is None and "sha256" not in result.text
    assert len(result.asked) == 1 and "patrick" in result.asked[0] and "1" in result.asked[0]


def test_removing_someone_unknown_changes_nothing(script, current):
    cloud = FakeCloud(current)
    result = run(script, cloud, "remove", "nobody")
    assert result.code == 1 and cloud.written == [] and "nobody" in result.text


def test_the_last_caller_cannot_be_removed(script, current):
    cloud = FakeCloud({"gabriel": current["gabriel"]})
    result = run(script, cloud, "remove", "gabriel")
    assert result.code == 1 and cloud.written == [] and "last" in result.text.lower()


@pytest.mark.parametrize("reply", ["n", "", "no"])
def test_a_declined_removal_changes_nothing(script, current, reply):
    cloud = FakeCloud(current)
    result = run(script, cloud, "remove", "patrick", answers=(reply,))
    assert result.code == 1 and cloud.written == [] and RESTART not in cloud.argument_lists


def test_a_removal_that_could_not_restart_says_so(script, current):
    cloud = FakeCloud(current)
    cloud.fail = {"run services update"}
    result = run(script, cloud, "remove", "patrick")
    assert result.code == 1 and "restart" in result.text.lower()


def test_remove_refuses_a_secret_that_does_not_load(script):
    cloud = FakeCloud("not json")
    result = run(script, cloud, "remove", "patrick")
    assert result.code == 1 and cloud.written == []
