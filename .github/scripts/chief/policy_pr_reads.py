"""Read exact GitHub PR snapshots for the advisory policy evaluator."""

import base64
import binascii
import json
import re
import subprocess

from .policy_pr import EvidenceUnavailable, _sha

_REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")
_MAX_FILE = 256 * 1024


def github_get(route, pages=False):
    """The token is inherited by gh, and the evaluator makes GETs only."""
    argv = ["gh", "api", "--hostname", "github.com", "--method", "GET", route]
    if pages:
        argv += ["--paginate", "--slurp"]
    try:
        result = subprocess.run(argv, capture_output=True, timeout=35, check=True)
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError):
        raise EvidenceUnavailable("GitHub evidence read did not complete") from None


def _repo(value):
    if not isinstance(value, str) or not _REPO.fullmatch(value):
        raise EvidenceUnavailable("GitHub repository identity was not verified")
    if value.rsplit("/", 1)[-1] in {".", ".."}:
        raise EvidenceUnavailable("GitHub repository identity was not verified")
    return f"repos/{value}"


def _pr(repo, number):
    if type(number) is not int or number < 1:
        raise EvidenceUnavailable("GitHub PR number was not verified")
    return f"{_repo(repo)}/pulls/{number}"


def _pages(response):
    if (
        not isinstance(response, list)
        or not response
        or any(not isinstance(page, list) for page in response)
        or any(len(page) != 100 for page in response[:-1])
        or len(response[-1]) > 100
    ):
        raise EvidenceUnavailable("GitHub evidence pages were incomplete")
    return [row for page in response for row in page]


class PolicyReads:
    """Only complete, immutable tree and blob reads can establish absence or contents."""

    def __init__(self, get=github_get):
        self.get = get
        self.trees = {}
        self.commits = {}

    def v3(self, repo):
        payload = self.get(f"{_repo(repo)}/git/ref/tags/v3")
        ref = payload.get("object") if isinstance(payload, dict) else None
        if not isinstance(ref, dict) or ref.get("type") != "commit" or not _sha(ref.get("sha")):
            raise EvidenceUnavailable("the active v3 commit was not verified")
        return ref["sha"]

    def open_prs(self, repo):
        return _pages(self.get(f"{_repo(repo)}/pulls?state=open&per_page=100", pages=True))

    def run(self, repo, run_id):
        if type(run_id) is not int or run_id < 1:
            raise EvidenceUnavailable("GitHub workflow run number was not verified")
        return self.get(f"{_repo(repo)}/actions/runs/{run_id}")

    def pr(self, repo, number):
        return self.get(_pr(repo, number))

    def files(self, repo, number):
        return _pages(self.get(f"{_pr(repo, number)}/files?per_page=100", pages=True))

    def reviews(self, repo, number):
        return _pages(self.get(f"{_pr(repo, number)}/reviews?per_page=100", pages=True))

    def tree(self, prefix, sha):
        if (prefix, sha) not in self.trees:
            payload = self.get(f"{prefix}/git/trees/{sha}")
            if (
                not isinstance(payload, dict)
                or payload.get("sha") != sha
                or payload.get("truncated") is not False
                or not isinstance(payload.get("tree"), list)
            ):
                raise EvidenceUnavailable("GitHub returned an incomplete commit tree")
            entries = {}
            for row in payload["tree"]:
                name = row.get("path") if isinstance(row, dict) else None
                if not isinstance(name, str) or not name or "/" in name or name in entries:
                    raise EvidenceUnavailable("GitHub returned an ambiguous commit tree")
                entries[name] = row
            self.trees[prefix, sha] = entries
        return self.trees[prefix, sha]

    def file(self, repo, commit, path, expected):
        prefix = _repo(repo)
        if not _sha(commit) or not isinstance(path, str):
            raise EvidenceUnavailable("GitHub file revision was not verified")
        parts = path.split("/")
        if any(part in {"", ".", ".."} or "\x00" in part for part in parts):
            raise EvidenceUnavailable("GitHub file path was not verified")
        if (prefix, commit) not in self.commits:
            payload = self.get(f"{prefix}/git/commits/{commit}")
            root = payload.get("tree") if isinstance(payload, dict) else None
            if (
                not isinstance(root, dict)
                or not _sha(root.get("sha"))
                or payload.get("sha") != commit
            ):
                raise EvidenceUnavailable("GitHub commit tree identity was not verified")
            self.commits[prefix, commit] = root["sha"]
        sha = self.commits[prefix, commit]
        for index, name in enumerate(parts):
            item = self.tree(prefix, sha).get(name)
            if item is None:
                if expected is not None:
                    raise EvidenceUnavailable("GitHub changed-file blob was absent from its commit")
                return None
            sha = item.get("sha")
            if not _sha(sha):
                raise EvidenceUnavailable("GitHub file tree entry had no verified identity")
            if index < len(parts) - 1:
                if item.get("type") != "tree" or item.get("mode") != "040000":
                    raise EvidenceUnavailable("GitHub file path did not traverse regular trees")
            elif item.get("type") != "blob" or item.get("mode") not in {"100644", "100755"}:
                raise EvidenceUnavailable("GitHub policy input was not a regular file")
        if expected is not None and sha != expected:
            raise EvidenceUnavailable("GitHub changed-file blob did not match its commit")
        body = self.get(f"{prefix}/git/blobs/{sha}")
        if (
            not isinstance(body, dict)
            or body.get("sha") != sha
            or body.get("encoding") != "base64"
            or type(body.get("size")) is not int
            or not 0 <= body["size"] <= _MAX_FILE
            or not isinstance(body.get("content"), str)
            or len(body["content"]) > _MAX_FILE * 2
        ):
            raise EvidenceUnavailable("GitHub file blob was incomplete")
        try:
            raw = base64.b64decode(body["content"].replace("\n", ""), validate=True)
            if len(raw) != body["size"]:
                raise EvidenceUnavailable("GitHub file blob had the wrong size")
            return raw.decode("utf-8")
        except (binascii.Error, UnicodeError):
            raise EvidenceUnavailable("GitHub file blob was not valid UTF-8 text") from None
