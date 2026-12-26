"""End-to-end tests for the CLI against a fake GitHub contents API."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import pytest

from tests.conftest import API, FakeGitHub

ENTRY = {
    "repository": "org/deploy",
    "branch": "main",
    "file": "apps/deployment.yaml",
}
IMAGE = "ghcr.io/org/app:1.1.0"
MANIFEST = "containers:\n  - name: app\n    image: ghcr.io/org/app:1.0.0\n"
UPDATED = "containers:\n  - name: app\n    image: ghcr.io/org/app:1.1.0\n"

Run = Callable[..., int]
WriteConfig = Callable[..., str]


def test_dry_run_does_not_write(github: FakeGitHub, write_config: WriteConfig, run: Run) -> None:
    github.add_file("org/deploy", "main", "apps/deployment.yaml", MANIFEST)

    assert run("--config", write_config([ENTRY]), IMAGE) == 0

    assert github.puts == []


def test_apply_commits_new_content(github: FakeGitHub, write_config: WriteConfig, run: Run) -> None:
    github.add_file("org/deploy", "main", "apps/deployment.yaml", MANIFEST)

    assert run("--config", write_config([ENTRY]), "--apply", IMAGE) == 0

    assert len(github.puts) == 1
    put = github.puts[0]
    assert put["url"] == f"{API}/repos/org/deploy/contents/apps/deployment.yaml"
    assert put["decoded"] == UPDATED
    assert put["branch"] == "main"
    assert put["sha"] == "sha-apps/deployment.yaml"
    assert put["message"] == "fix: update image to ghcr.io/org/app:1.1.0"
    assert put["committer"] == {
        "name": "Replacer Bot",
        "email": "replacer-bot@localhost.localdomain",
    }


def test_file_is_fetched_once(github: FakeGitHub, write_config: WriteConfig, run: Run) -> None:
    github.add_file("org/deploy", "main", "apps/deployment.yaml", MANIFEST)

    assert run("--config", write_config([ENTRY]), "--apply", IMAGE) == 0

    assert github.gets == [f"{API}/repos/org/deploy/contents/apps/deployment.yaml?ref=main"]


def test_branch_is_url_encoded(github: FakeGitHub, write_config: WriteConfig, run: Run) -> None:
    entry = {**ENTRY, "branch": "release v1"}

    run("--config", write_config([entry]), IMAGE)

    assert github.gets == [f"{API}/repos/org/deploy/contents/apps/deployment.yaml?ref=release%20v1"]


def test_commit_options(
    github: FakeGitHub, write_config: WriteConfig, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    github.add_file("org/deploy", "main", "apps/deployment.yaml", MANIFEST)
    monkeypatch.setenv("GIT_COMMIT_NAME", "Deploy Bot")

    code = run(
        "--config",
        write_config([ENTRY]),
        "--apply",
        "--email",
        "bot@example.com",
        "--message",
        "chore: deploy {}",
        IMAGE,
    )

    assert code == 0
    assert github.puts[0]["committer"] == {"name": "Deploy Bot", "email": "bot@example.com"}
    assert github.puts[0]["message"] == "chore: deploy ghcr.io/org/app:1.1.0"


def test_no_commit_when_image_is_current(
    github: FakeGitHub, write_config: WriteConfig, run: Run
) -> None:
    github.add_file("org/deploy", "main", "apps/deployment.yaml", UPDATED)

    assert run("--config", write_config([ENTRY]), "--apply", IMAGE) == 0

    assert github.puts == []


def test_no_commit_when_image_is_not_referenced(
    github: FakeGitHub, write_config: WriteConfig, run: Run
) -> None:
    github.add_file("org/deploy", "main", "apps/deployment.yaml", "image: ghcr.io/org/other:1\n")

    assert run("--config", write_config([ENTRY]), "--apply", IMAGE) == 0

    assert github.puts == []


def test_invalid_image_is_rejected(
    github: FakeGitHub, write_config: WriteConfig, run: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("--config", write_config([ENTRY]), "--apply", "not an image") == 1

    assert github.gets == []
    assert "is not a valid image url" in capsys.readouterr().out


def test_yaml_config(github: FakeGitHub, tmp_path: Path, run: Run) -> None:
    github.add_file("org/deploy", "main", "apps/deployment.yaml", MANIFEST)
    config = tmp_path / "gitops-image-replacer.yaml"
    config.write_text(
        "gitops-image-replacer:\n"
        "  - repository: org/deploy\n"
        "    branch: main\n"
        "    file: apps/deployment.yaml\n"
    )

    assert run("--config", str(config), "--apply", IMAGE) == 0

    assert github.puts[0]["decoded"] == UPDATED


def test_multiple_targets(github: FakeGitHub, write_config: WriteConfig, run: Run) -> None:
    other = {**ENTRY, "repository": "org/other", "branch": "develop"}
    github.add_file("org/deploy", "main", "apps/deployment.yaml", MANIFEST)
    github.add_file("org/other", "develop", "apps/deployment.yaml", MANIFEST)

    assert run("--config", write_config([ENTRY, other]), "--apply", IMAGE) == 0

    assert [put["branch"] for put in github.puts] == ["main", "develop"]


@pytest.mark.parametrize("status", [401, 404, 500])
def test_precheck_failure_stops_before_any_write(
    github: FakeGitHub, write_config: WriteConfig, run: Run, status: int
) -> None:
    other = {**ENTRY, "repository": "org/other"}
    github.add_file("org/deploy", "main", "apps/deployment.yaml", MANIFEST)
    github.get_status["org/other"] = status

    assert run("--config", write_config([ENTRY, other]), "--apply", IMAGE) == 1

    assert github.puts == []


def test_failed_update_sets_exit_code(
    github: FakeGitHub, write_config: WriteConfig, run: Run
) -> None:
    github.add_file("org/deploy", "main", "apps/deployment.yaml", MANIFEST)
    github.put_status = 409

    assert run("--config", write_config([ENTRY]), "--apply", IMAGE) == 1


def test_missing_token(
    github: FakeGitHub, write_config: WriteConfig, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN")

    assert run("--config", write_config([ENTRY]), IMAGE) == 1

    assert github.gets == []


def test_missing_config_file(github: FakeGitHub, tmp_path: Path, run: Run) -> None:
    assert run("--config", str(tmp_path / "missing.json"), IMAGE) == 1


def test_config_without_entry_is_a_noop(github: FakeGitHub, tmp_path: Path, run: Run) -> None:
    config = tmp_path / "gitops-image-replacer.json"
    config.write_text('{"something-else": []}')

    assert run("--config", str(config), "--apply", IMAGE) == 0

    assert github.gets == []


def test_ci_mode_requires_git_ref(github: FakeGitHub, write_config: WriteConfig, run: Run) -> None:
    assert run("--config", write_config([ENTRY]), "--ci", IMAGE) == 1


@pytest.mark.parametrize(
    ("rule", "git_ref", "updated"),
    [
        ({"when": "^refs/heads/main$"}, "refs/heads/main", True),
        ({"when": "^refs/heads/main$"}, "refs/heads/feature", False),
        ({"except": "^refs/tags/"}, "refs/heads/main", True),
        ({"except": "^refs/tags/"}, "refs/tags/v1.0.0", False),
        ({"when": "^refs/heads/", "except": "^refs/heads/wip-"}, "refs/heads/wip-x", False),
    ],
)
def test_ci_mode_filters_by_git_ref(
    github: FakeGitHub,
    write_config: WriteConfig,
    run: Run,
    monkeypatch: pytest.MonkeyPatch,
    rule: dict[str, str],
    git_ref: str,
    updated: bool,
) -> None:
    github.add_file("org/deploy", "main", "apps/deployment.yaml", MANIFEST)
    monkeypatch.setenv("GITHUB_REF", git_ref)

    assert run("--config", write_config([{**ENTRY, **rule}]), "--ci", "--apply", IMAGE) == 0

    assert len(github.puts) == (1 if updated else 0)


def test_rules_are_ignored_without_ci_mode(
    github: FakeGitHub, write_config: WriteConfig, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    github.add_file("org/deploy", "main", "apps/deployment.yaml", MANIFEST)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/feature")
    entry = {**ENTRY, "when": "^refs/heads/main$"}

    assert run("--config", write_config([entry]), "--apply", IMAGE) == 0

    assert len(github.puts) == 1


def test_verbose_prints_contents(
    github: FakeGitHub, write_config: WriteConfig, run: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    github.add_file("org/deploy", "main", "apps/deployment.yaml", MANIFEST)

    assert run("--config", write_config([ENTRY]), "--verbose", IMAGE) == 0

    out = capsys.readouterr().out
    assert "#### BEGIN OF SOURCE FILE apps/deployment.yaml ####" in out
    assert "#### BEGIN OF DESIRED FILE apps/deployment.yaml ####" in out


def test_helm_chart_reference_with_oci_scheme(
    github: FakeGitHub, write_config: WriteConfig, run: Run
) -> None:
    github.add_file(
        "org/deploy", "main", "apps/deployment.yaml", "chart: oci://ghcr.io/org/chart:1.1.0\n"
    )

    assert run("--config", write_config([ENTRY]), "--apply", "oci://ghcr.io/org/chart:1.2.0") == 0

    assert github.puts[0]["decoded"] == "chart: oci://ghcr.io/org/chart:1.2.0\n"
    assert github.puts[0]["message"] == "fix: update image to oci://ghcr.io/org/chart:1.2.0"
