"""Tests for parsing the image argument and replacing references in a file."""

from __future__ import annotations

import pytest

from gitops_image_replacer.__main__ import parse_image_name, replace_image

DIGEST = "sha256:" + "a" * 64
OTHER_DIGEST = "sha256:" + "b" * 64


@pytest.mark.parametrize(
    ("image", "name"),
    [
        ("nginx", "nginx"),
        ("nginx:1.27", "nginx"),
        ("nginx:1234", "nginx"),
        ("foo/bar:1.0.0", "foo/bar"),
        ("docker.io/foo/bar:2.0.0", "docker.io/foo/bar"),
        ("registry.example.com/app:1", "registry.example.com/app"),
        ("registry.example.com:5000/team/app:1.0", "registry.example.com:5000/team/app"),
        ("localhost:5000/app:1", "localhost:5000/app"),
        ("localhost:5000/app", "localhost:5000/app"),
        ("ghcr.io/org/team/app:1.0", "ghcr.io/org/team/app"),
        (f"ghcr.io/org/app:1.0@{DIGEST}", "ghcr.io/org/app"),
        (f"ghcr.io/org/app@{DIGEST}", "ghcr.io/org/app"),
        ("ghcr.io/org/my_app.v2:feature-x_1", "ghcr.io/org/my_app.v2"),
        ("oci://ghcr.io/org/chart:1.2.0", "ghcr.io/org/chart"),
    ],
)
def test_parse_image_name(image: str, name: str) -> None:
    assert parse_image_name(image) == name


@pytest.mark.parametrize(
    "image",
    [
        "",
        "!!!",
        "foo bar",
        "foo/bar:",
        "foo//bar:1",
        "/foo:1",
        "foo/:1",
        "foo/bar:1:2",
        "foo/bar@sha256:abc",
        "foo/bar:1.0\n",
        "oci://",
        "https://ghcr.io/org/app:1.0",
    ],
)
def test_parse_image_name_rejects_invalid_references(image: str) -> None:
    assert parse_image_name(image) is None


@pytest.mark.parametrize(
    "current",
    [
        "ghcr.io/org/app",
        "ghcr.io/org/app:1.0.0",
        "ghcr.io/org/app:latest",
        f"ghcr.io/org/app@{DIGEST}",
        f"ghcr.io/org/app:1.0.0@{DIGEST}",
    ],
)
@pytest.mark.parametrize(
    "image",
    [
        "ghcr.io/org/app:2.0.0",
        f"ghcr.io/org/app@{OTHER_DIGEST}",
        f"ghcr.io/org/app:2.0.0@{OTHER_DIGEST}",
    ],
)
def test_replaces_tag_and_digest(current: str, image: str) -> None:
    content = f"containers:\n  - image: {current}\n    name: app\n"

    assert replace_image(content, "ghcr.io/org/app", image) == (
        f"containers:\n  - image: {image}\n    name: app\n"
    )


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ('image: "ghcr.io/org/app:1.0.0"', 'image: "ghcr.io/org/app:2.0.0"'),
        ("image: 'ghcr.io/org/app:1.0.0'", "image: 'ghcr.io/org/app:2.0.0'"),
        ("image: ghcr.io/org/app:1.0.0 # pinned", "image: ghcr.io/org/app:2.0.0 # pinned"),
        ('{"image": "ghcr.io/org/app:1.0.0"}', '{"image": "ghcr.io/org/app:2.0.0"}'),
        ("FROM ghcr.io/org/app:1.0.0 AS base", "FROM ghcr.io/org/app:2.0.0 AS base"),
    ],
)
def test_preserves_surrounding_text(line: str, expected: str) -> None:
    assert replace_image(line, "ghcr.io/org/app", "ghcr.io/org/app:2.0.0") == expected


def test_replaces_every_occurrence() -> None:
    content = "a: ghcr.io/org/app:1.0.0\nb: ghcr.io/org/app:1.1.0\n"

    assert replace_image(content, "ghcr.io/org/app", "ghcr.io/org/app:2.0.0") == (
        "a: ghcr.io/org/app:2.0.0\nb: ghcr.io/org/app:2.0.0\n"
    )


@pytest.mark.parametrize(
    "other",
    [
        "ghcr.io/org/app-sidecar:1.0.0",
        "ghcr.io/org/application:1.0.0",
        "ghcr.io/org/app_worker:1.0.0",
        "ghcr.io/org/app.v2:1.0.0",
        "ghcr.io/org/app/sub:1.0.0",
        "ghcr.io/org/other:1.0.0",
        "ghcr.io/other/app:1.0.0",
    ],
)
def test_leaves_other_images_untouched(other: str) -> None:
    content = f"a: ghcr.io/org/app:1.0.0\nb: {other}\n"

    assert replace_image(content, "ghcr.io/org/app", "ghcr.io/org/app:2.0.0") == (
        f"a: ghcr.io/org/app:2.0.0\nb: {other}\n"
    )


def test_name_without_registry_matches_qualified_reference() -> None:
    content = "image: docker.io/foo/bar:1.0.0\n"

    assert replace_image(content, "foo/bar", "foo/bar:2.0.0") == "image: docker.io/foo/bar:2.0.0\n"


def test_dots_in_the_name_are_literal() -> None:
    content = "image: ghcrXio/org/app:1.0.0\n"

    assert replace_image(content, "ghcr.io/org/app", "ghcr.io/org/app:2.0.0") == content


def test_registry_port_is_not_mistaken_for_a_tag() -> None:
    content = "image: localhost:5000/app:1.0.0\n"

    assert replace_image(content, "localhost:5000/app", "localhost:5000/app:2.0.0") == (
        "image: localhost:5000/app:2.0.0\n"
    )


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("chart: oci://ghcr.io/org/chart:1.1.0", "chart: oci://ghcr.io/org/chart:1.2.0"),
        ("chart: ghcr.io/org/chart:1.1.0", "chart: ghcr.io/org/chart:1.2.0"),
        ("repoURL: oci://ghcr.io/org", "repoURL: oci://ghcr.io/org"),
    ],
)
def test_oci_scheme_of_the_argument_is_not_written(line: str, expected: str) -> None:
    image = "oci://ghcr.io/org/chart:1.2.0"
    name = parse_image_name(image)
    assert name is not None

    assert replace_image(line, name, image) == expected
