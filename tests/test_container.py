"""Tests-first contract for the container image (deployment-plan.md, Stage 5).

The hosted server runs in a container. These checks read the `Dockerfile` and `.dockerignore` as text, so
they need no Docker, no network and no key. They guard the things that must never go wrong in an image:
a secret baked into it, the server running as root, local credential files copied in, or an image that
runs something other than this checkout. Whether the image really builds and serves is checked by
building and running it (recorded in CHECKS.md), not here.

Interface the implementation must provide
-----------------------------------------
Dockerfile
  * one base image, `python:<3.11 or newer>-slim`, with an explicit version tag (never `latest`)
  * installs THIS checkout (copies pyproject.toml, LICENSE, PYPI.md and src, then `pip install .`) rather
    than a published package, with no pip cache and without the test extras
  * `ENV FASTFLIGHTS_HOST=0.0.0.0` so the platform can reach it (the server then insists on
    FASTFLIGHTS_ALLOWED_HOSTS at start-up) and `ENV PYTHONUNBUFFERED=1` so logs appear at once
  * a non-root `USER` before the command; the command is `["fastflights-mcp", "--http"]` in exec form
  * no secret of any kind: no key, token or token hash in ENV, ARG or any other line
  * copies named paths only (no `COPY . .`, no ADD), and every path it copies exists in the repository
.dockerignore
  * keeps credentials and clutter out of the build context: env.local, .env, recovery-code files, .git,
    .venv, caches, build output, the local plan and the transcripts
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SECRET_NAMES = ("SEARCHAPI_API_KEY", "FASTFLIGHTS_CALLER_TOKENS", "API_KEY", "TOKEN", "SECRET", "PASSWORD")


def instructions(text: str) -> list[tuple[str, str]]:
    """(INSTRUCTION, arguments) pairs: comments dropped, backslash continuations joined."""
    joined, pending = [], ""
    for line in text.splitlines():
        stripped = line.strip()
        if not pending and (not stripped or stripped.startswith("#")):
            continue
        if stripped.endswith("\\"):
            pending += stripped[:-1] + " "
            continue
        joined.append(pending + stripped)
        pending = ""
    pairs = []
    for line in joined:
        keyword, _, rest = line.partition(" ")
        pairs.append((keyword.upper(), rest.strip()))
    return pairs


@pytest.fixture(scope="module")
def dockerfile() -> str:
    path = ROOT / "Dockerfile"
    assert path.is_file(), "Dockerfile is missing"
    return path.read_text()


@pytest.fixture(scope="module")
def steps(dockerfile):
    return instructions(dockerfile)


def of(steps, keyword):
    return [rest for key, rest in steps if key == keyword]


def environment(steps) -> dict[str, str]:
    values = {}
    for rest in of(steps, "ENV"):
        for name, value in re.findall(r'(\w+)=("[^"]*"|\S*)', rest):
            values[name] = value.strip('"')
    return values


# --- the base image ------------------------------------------------------------------------

def test_there_is_one_slim_python_base_with_a_pinned_version(steps):
    bases = of(steps, "FROM")
    assert len(bases) == 1, "a single stage keeps the image easy to audit"
    match = re.fullmatch(r"python:(\d+)\.(\d+)(?:\.\d+)?-slim(?:-\w+)?(?:@sha256:[0-9a-f]{64})?", bases[0])
    assert match, f"unexpected base image: {bases[0]}"
    assert (int(match[1]), int(match[2])) >= (3, 11)


# --- what goes into the image --------------------------------------------------------------

def test_it_installs_this_checkout_and_not_a_published_package(steps):
    installs = [rest for rest in of(steps, "RUN") if "pip install" in rest]
    assert len(installs) == 1
    command = installs[0]
    assert re.search(r"pip install\b.*\s\.(\s|$)", command), command
    assert "fastflights-mcp" not in command and "[test]" not in command and "pytest" not in command
    assert "--no-cache-dir" in command or environment(steps).get("PIP_NO_CACHE_DIR") in {"1", "true"}


def test_it_copies_named_paths_and_all_of_them_exist(steps):
    assert of(steps, "ADD") == []
    copied = []
    for rest in of(steps, "COPY"):
        parts = [part for part in rest.split() if not part.startswith("--")]
        assert parts[-1] != "." or len(parts) > 2
        sources = parts[:-1]
        assert "." not in sources and "./" not in sources, "copying the whole directory is not allowed"
        copied += sources
    assert {"pyproject.toml", "LICENSE", "PYPI.md", "src"} <= set(copied), copied
    for source in copied:
        assert (ROOT / source).exists(), f"{source} does not exist"


def test_it_does_not_copy_local_credentials_or_plans_by_name(steps):
    copied = " ".join(rest for key, rest in steps if key in {"COPY", "ADD"})
    for forbidden in ("env", ".env", "Recovery", "deployment-plan", "transcripts", ".git"):
        assert forbidden not in copied.replace("pyproject.toml", ""), forbidden


# --- secrets -------------------------------------------------------------------------------

def test_no_secret_is_baked_into_the_image(dockerfile, steps):
    for key, rest in steps:
        if key in {"ENV", "ARG", "LABEL"}:
            names = re.findall(r"(\w+)=", rest) or rest.split()[:1]
            for name in names:
                assert not any(word in name.upper() for word in SECRET_NAMES), f"{key} {name}"
    assert not re.search(r"ffm_[A-Za-z0-9_-]{8,}|sha256:[0-9a-f]{16,}|[0-9a-f]{40,}", dockerfile)


# --- how it runs ---------------------------------------------------------------------------

def test_it_listens_beyond_loopback_and_logs_at_once(steps):
    values = environment(steps)
    assert values.get("FASTFLIGHTS_HOST") == "0.0.0.0"
    assert values.get("PYTHONUNBUFFERED") == "1"
    assert "FASTFLIGHTS_ALLOWED_HOSTS" not in values, "the public hostname belongs to the deployment"
    assert "PORT" not in values, "the platform chooses the port"


def test_it_runs_as_a_non_root_user_set_before_the_command(steps):
    keys = [key for key, _ in steps]
    users = of(steps, "USER")
    assert users, "no USER: the server would run as root"
    assert users[-1].split(":")[0] not in {"root", "0"}
    assert max(i for i, key in enumerate(keys) if key == "USER") < keys.index("CMD")


def test_it_starts_the_http_server_in_exec_form(steps):
    assert of(steps, "ENTRYPOINT") == []
    commands = of(steps, "CMD")
    assert commands == ['["fastflights-mcp", "--http"]']


# --- the build context ---------------------------------------------------------------------

@pytest.fixture(scope="module")
def ignored() -> set[str]:
    path = ROOT / ".dockerignore"
    assert path.is_file(), ".dockerignore is missing"
    return {line.strip().rstrip("/") for line in path.read_text().splitlines()
            if line.strip() and not line.startswith("#")}


@pytest.mark.parametrize("entry", [
    "env.local", ".env", "*Recovery-Codes*", ".git", ".venv", "__pycache__", ".pytest_cache",
    "build", "dist", "*.egg-info", "deployment-plan.md", "transcripts",
])
def test_the_build_context_leaves_out(ignored, entry):
    assert entry in ignored or f"**/{entry}" in ignored, f"{entry} is not in .dockerignore"


def test_nothing_in_dockerignore_removes_what_the_image_needs(ignored):
    for needed in ("pyproject.toml", "LICENSE", "PYPI.md", "src"):
        assert needed not in ignored, f"{needed} would be missing from the build"
