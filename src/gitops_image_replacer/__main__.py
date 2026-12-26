#!/usr/bin/env python3
# gitops-image-replacer
#
# Accepts a container image format as argument and scans and updates
# the tag and/or the digest of an image url in one or more GitHub repositories.
#
# Author: Simon Lauger <simon@lauger.de>
#
# Notes:
# - Defaults to JSON config (gitops-image-replacer.json). YAML is supported as fallback.
# - Uses safe regex replacement with re.escape(image_name).
# - Uses requests.Session with retry & timeout.
# - Avoids printing full file contents unless --verbose is set.
#
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import urllib.parse

import requests
import yaml
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from yaml.loader import SafeLoader

DEFAULT_CONFIG = "gitops-image-replacer.json"
TAG_DIGEST_PATTERN = r"(:(?P<tag>[\w.\-_]{1,127})|)?(@(?P<digest>sha256:[a-f0-9]{64}))?"

# The image name must end here: no further name characters or path segments may follow,
# otherwise "org/app" would also match "org/app-sidecar" or "org/app/sub".
IMAGE_NAME_END = r"(?![\w/-]|\.\w)"

# registry (optionally with port) and any number of path segments, then tag and digest
IMAGE_PATTERN = r"(?P<name>[\w.\-]+(?::\d+(?=/))?(?:/[\w.\-]+)*)" + TAG_DIGEST_PATTERN


OCI_SCHEME = "oci://"


def strip_scheme(image: str) -> str:
    """
    Remove the oci:// scheme of a Helm chart reference, files keep their own prefix.
    """
    return image[len(OCI_SCHEME) :] if image.startswith(OCI_SCHEME) else image


def parse_image_name(image: str) -> str | None:
    """
    Return the image name without tag and digest, or None if the image url is not valid.
    """
    result = re.fullmatch(IMAGE_PATTERN, strip_scheme(image))
    if not result:
        return None

    return result.group("name")


def replace_image(content: str, image_name: str, image: str) -> str:
    """
    Replace every reference to image_name (with any tag and digest) by image.
    """
    pattern = re.escape(image_name) + IMAGE_NAME_END + TAG_DIGEST_PATTERN
    return re.sub(pattern, strip_scheme(image), content)


def make_session() -> requests.Session:
    sess = requests.Session()
    retries = Retry(
        total=5,
        read=5,
        connect=5,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET", "PUT", "HEAD"]),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retries)
    sess.mount("https://", adapter)
    sess.mount("http://", adapter)
    return sess


def main() -> None:
    parser = argparse.ArgumentParser(description="command line arguments.")
    parser.add_argument(
        "--config",
        metavar="<file>",
        type=str,
        help=f'configuration file (defaults to "{DEFAULT_CONFIG}")',
        default=DEFAULT_CONFIG,
        required=False,
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help=(
            "if set the changes will be applied to the repository, "
            "otherwise the script runs in dry-run mode"
        ),
        required=False,
    )
    parser.add_argument(
        "--ci",
        action="store_true",
        help=(
            "enable the CI mode, which validates the environment variable GITHUB_REF "
            "against patterns in the config file"
        ),
        required=False,
    )
    parser.add_argument(
        "image",
        metavar="<string>",
        help="docker image (e.g. docker.io/foo/bar:2.0.0)",
        type=str,
        default=None,
    )
    parser.add_argument(
        "--name",
        metavar="<string>",
        help="author name which is used during the commit of the changes (env: GIT_COMMIT_NAME)",
        type=str,
        default=os.getenv("GIT_COMMIT_NAME", "Replacer Bot"),
    )
    parser.add_argument(
        "--email",
        metavar="<string>",
        help="email which is used during the commit of the changes (env: GIT_COMMIT_EMAIL)",
        type=str,
        default=os.getenv("GIT_COMMIT_EMAIL", "replacer-bot@localhost.localdomain"),
    )
    parser.add_argument(
        "--message",
        metavar="<string>",
        help='commit message template (default to "fix: update image to {}")',
        type=str,
        default="fix: update image to {}",
    )
    parser.add_argument(
        "--api",
        metavar="<string>",
        help='URL to the GitHub API (default: "https://api.github.com"; env: GITHUB_API_URL)',
        type=str,
        default=os.getenv("GITHUB_API_URL", "https://api.github.com"),
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="enable verbose logging (prints file contents and desired state)",
        required=False,
    )

    args = parser.parse_args()

    # get variables from environment
    git_ref = os.getenv("GITHUB_REF", os.getenv("GIT_REF", None))
    github_token = os.getenv("GITHUB_TOKEN", None)

    # validate variables
    if not github_token:
        print("error: GITHUB_TOKEN is not set")
        sys.exit(1)

    if args.ci and not git_ref:
        print("error: GITHUB_REF is not set (required in --ci mode)")
        sys.exit(1)

    # load config file
    if not os.path.exists(args.config):
        print(f"error: config file {args.config} does not exist")
        sys.exit(1)

    with open(args.config, "r") as f:
        if args.config.endswith(".json"):
            config = json.load(f)
        else:
            config = yaml.load(f, Loader=SafeLoader)

    if "gitops-image-replacer" not in config:
        print("info: no gitops-image-replacer entry found in config, exiting")
        sys.exit(0)

    # validate image and capture components
    image_name = parse_image_name(args.image)
    if image_name is None:
        print(f"error: it seems that '{args.image}' is not a valid image url")
        sys.exit(1)

    print("info: run replacer for image " + image_name)

    # default to exit code 0
    exit_code = 0

    if not args.apply:
        print("info: running in dry-run, no changes will be applied")

    session = make_session()
    headers = {
        "Authorization": f"token {github_token}",
        "Accept": "application/vnd.github.v3+json",
    }
    timeout = 30

    # precheck block (cache responses for later reuse)
    cache = {}
    for repo in config["gitops-image-replacer"]:
        repo_path = repo["repository"]
        branch = repo["branch"]
        file_path = repo["file"]
        cache_key = f"{repo_path}:{branch}:{file_path}"

        print(
            f"info: validate if {file_path} from repository {repo_path} in branch {branch} exists"
        )

        # Use GET for reliability; do not decode content here
        url = f"{args.api}/repos/{repo_path}/contents/{file_path}?ref={urllib.parse.quote(branch)}"
        if args.verbose:
            print(url)
        precheck = session.get(url, headers=headers, timeout=timeout)
        if precheck.status_code == 401:
            print(
                "error: 401 unauthorized - "
                "maybe your token does not have access to the defined repository"
            )
            exit_code = 1
        elif precheck.status_code == 404:
            print("error: 404 not found - make sure that the file exists in the defined target")
            exit_code = 1
        elif precheck.status_code != 200:
            print(f"error: unknown error with HTTP code {precheck.status_code}")
            exit_code = 1
        else:
            # Cache successful response for later reuse
            cache[cache_key] = precheck.json()

    if exit_code != 0:
        sys.exit(exit_code)

    # replace block
    for repo in config["gitops-image-replacer"]:
        repo_path = repo["repository"]
        branch = repo["branch"]
        file_path = repo["file"]

        if args.ci:
            if "when" in repo:
                if not re.match(repo["when"], git_ref or ""):
                    print(f"info: git-ref {git_ref} does not match when pattern ('{repo['when']}')")
                    continue
                else:
                    print(f"info: git-ref {git_ref} matches when pattern ('{repo['when']}')")
            if "except" in repo:
                if re.match(repo["except"], git_ref or ""):
                    print(f"info: git-ref {git_ref} matches except pattern ('{repo['except']}')")
                    continue
                else:
                    print(
                        f"info: git-ref {git_ref} does not match except pattern "
                        f"('{repo['except']}')"
                    )

        # get file (reuse cached data from precheck if available)
        cache_key = f"{repo_path}:{branch}:{file_path}"
        if cache_key in cache:
            print(f"info: using cached data for {file_path} from repository {repo_path}")
            fetch_json = cache[cache_key]
        else:
            print(f"info: fetch {file_path} from repository {repo_path} in branch {branch}")
            fetch_url = (
                f"{args.api}/repos/{repo_path}/contents/{file_path}"
                f"?ref={urllib.parse.quote(branch)}"
            )
            fetch = session.get(fetch_url, headers=headers, timeout=timeout)
            if fetch.status_code != 200:
                try:
                    fetch_json = fetch.json()
                    msg = fetch_json.get("message", "unknown error")
                except Exception:
                    msg = "unknown error"
                print(f"error: {msg}")
                exit_code = 1
                continue
            fetch_json = fetch.json()

        content_original = base64.b64decode(fetch_json["content"]).decode("utf-8")

        if args.verbose:
            print(f"info: original content of {file_path}:")
            print(f"#### BEGIN OF SOURCE FILE {file_path} ####")
            print(content_original)
            print(f"#### END OF SOURCE FILE {file_path} ####")

        # replace image in target file
        content = replace_image(content_original, image_name, args.image)

        # check for changes
        if content == content_original:
            print(f"info: no outstanding changes are found in file {file_path}")
            continue

        if args.verbose:
            print(f"info: desired content of {file_path}:")
            print(f"#### BEGIN OF DESIRED FILE {file_path} ####")
            print(content)
            print(f"#### END OF DESIRED FILE {file_path} ####")

        if not args.apply:
            continue

        # update file in repository
        print(f"info: update {file_path} from repository {repo_path} in branch {branch}")
        put_url = f"{args.api}/repos/{repo_path}/contents/{file_path}"
        update = session.put(
            put_url,
            headers={**headers, "Content-Type": "application/json"},
            data=json.dumps(
                {
                    "committer": {
                        "name": args.name,
                        "email": args.email,
                    },
                    "message": args.message.format(args.image),
                    "branch": branch,
                    "content": base64.b64encode(content.encode("utf-8")).decode(),
                    "sha": fetch_json["sha"],
                }
            ),
            timeout=timeout,
        )

        try:
            update_json = update.json()
            print(json.dumps(update_json, indent=4))
        except Exception:
            print("warn: could not decode update response as JSON")

        if update.status_code not in (200, 201):
            exit_code = 1

    sys.exit(exit_code)


if __name__ == "__main__":
    main()
