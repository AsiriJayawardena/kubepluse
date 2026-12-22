"""In-memory GitHub and GitLab REST APIs for pull-request mode tests (no network).

`FakeGitHost(provider)` answers the requests `remediation/gitops/hosts.py` sends through an
`httpx.MockTransport` (`.transport`), with response bodies in the shapes the public API references
document (GitHub REST v3, GitLab REST v4): hand-written from those references, not captured from a
live host. It keeps branches, files per commit and pull (merge) requests, records every request
(`.requests`, `.calls`), checks the token header on each, and can fail a call (`fail`) with a
status, a timeout or a transport error.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Mapping
from typing import Any, Final
from urllib.parse import parse_qs, unquote

import httpx

TOKEN: Final = "ghp_FAKEtokenFAKEtokenFAKEtoken0123456789"  # noqa: S105 - a test token, never a real one
GITHUB_REPO: Final = "https://github.com/acme/gitops"
GITLAB_REPO: Final = "https://gitlab.example.com/platform/clusters/gitops"


def _sha(*parts: str) -> str:
    return hashlib.sha1("\0".join(parts).encode()).hexdigest()  # noqa: S324 - a fake commit id


class FakeGitHost:
    def __init__(
        self, provider: str, files: Mapping[str, str], *, token: str = TOKEN, base: str = "main"
    ) -> None:
        self.provider = provider
        self.token = token
        self.base = base
        head = _sha("root", *sorted(files))
        self.commits: dict[str, dict[str, str]] = {head: dict(files)}
        self.branches: dict[str, str] = {base: head}
        self.pulls: list[dict[str, Any]] = []
        self.requests: list[httpx.Request] = []
        self.calls: list[str] = []
        self.fail: dict[str, Any] = {}  # call -> HTTP status, "timeout" or "transport"
        self.fail_headers: dict[str, dict[str, str]] = {}  # call -> headers of its injected failure
        self.fail_paths: dict[str, int] = {}  # a requested path (no query) -> HTTP status
        # GitHub: a symbolic link -> its target; the contents API follows it to the target file.
        self.symlinks: dict[str, str] = {}
        self.transport = httpx.MockTransport(self.handle)

    # ------------------------------------------------------------ state helpers

    def file(self, branch: str, path: str) -> str | None:
        return self.commits[self.branches[branch]].get(path)

    def blob_sha(self, text: str) -> str:
        return _sha("blob", text)

    def add_pull(self, branch: str, *, state: str = "open", merged: bool = False) -> dict[str, Any]:
        number = len(self.pulls) + 1
        pull = {
            "number": number,
            "head": branch,
            "base": self.base,
            "title": "earlier",
            "body": "",
            "state": state,
            "merged": merged,
        }
        self.pulls.append(pull)
        return pull

    # ------------------------------------------------------------ transport

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        raw = request.url.raw_path.decode("ascii")
        path_part, _, query = raw.partition("?")
        params = {k: v[0] for k, v in parse_qs(query).items()}
        segments = [unquote(s) for s in path_part.split("/")[1:]]
        route = self._route_github if self.provider == "github" else self._route_gitlab
        call, handler = route(request.method, segments)
        self.calls.append(call)
        failure = self.fail.get(call)
        if failure == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if failure == "transport":
            raise httpx.ConnectError("refused", request=request)
        if isinstance(failure, int):
            # The body echoes the token, as a careless proxy might: it must never reach an error.
            return httpx.Response(
                failure,
                json={"message": f"injected failure; token was {self.token}"},
                headers=self.fail_headers.get(call, {}),
            )
        if path_part in self.fail_paths:
            return httpx.Response(self.fail_paths[path_part], json={"message": "injected failure"})
        if not self._authorised(request):
            return httpx.Response(401, json={"message": "Bad credentials"})
        body = json.loads(request.content) if request.content else {}
        return handler(params, body)

    def _authorised(self, request: httpx.Request) -> bool:
        if self.provider == "github":
            return request.headers.get("authorization") == f"Bearer {self.token}"
        return request.headers.get("private-token") == self.token

    @staticmethod
    def _json(status: int, data: Any, headers: Mapping[str, str] | None = None) -> httpx.Response:
        return httpx.Response(status, json=data, headers=dict(headers or {}))

    # ------------------------------------------------------------ GitHub REST v3

    def _route_github(self, method: str, s: list[str]) -> tuple[str, Any]:
        # /repos/{owner}/{repo}/...
        assert s[:3] == ["repos", "acme", "gitops"], s
        rest = s[3:]
        if method == "GET" and rest[:3] == ["git", "ref", "heads"]:
            return "get_branch", lambda p, b: self._gh_ref("/".join(rest[3:]))
        if method == "GET" and rest[:2] == ["git", "trees"]:
            return "list_tree", lambda p, b: self._gh_tree(rest[2])
        if method == "GET" and rest[:1] == ["contents"]:
            path = "/".join(rest[1:])
            if self._is_dir(path):  # a directory listing: part of listing a tree
                return "list_tree", lambda p, b: self._gh_listing(path, p.get("ref", self.base))
            return "get_file", lambda p, b: self._gh_contents(path, p.get("ref", self.base))
        if method == "POST" and rest == ["git", "refs"]:
            return "create_branch", lambda p, b: self._gh_create_ref(b)
        if method == "PUT" and rest[:1] == ["contents"]:
            return "commit_file", lambda p, b: self._gh_put("/".join(rest[1:]), b)
        if method == "GET" and rest == ["pulls"]:
            return "find_pull_request", lambda p, b: self._gh_find(p)
        if method == "POST" and rest == ["pulls"]:
            return "open_pull_request", lambda p, b: self._gh_open(b)
        if method == "GET" and rest[:1] == ["pulls"] and len(rest) == 2:
            return "get_pull_request", lambda p, b: self._gh_get(int(rest[1]))
        raise AssertionError(f"unexpected GitHub request {method} {s}")

    def _gh_pull(self, pull: Mapping[str, Any]) -> dict[str, Any]:
        n = pull["number"]
        return {
            "url": f"https://api.github.com/repos/acme/gitops/pulls/{n}",
            "id": 1000 + n,
            "html_url": f"https://github.com/acme/gitops/pull/{n}",
            "number": n,
            "state": "closed" if pull["state"] != "open" else "open",
            "title": pull["title"],
            "body": pull["body"],
            "draft": False,
            "merged": pull["merged"],
            "merged_at": "2026-12-21T10:00:00Z" if pull["merged"] else None,
            "head": {"ref": pull["head"], "label": f"acme:{pull['head']}"},
            "base": {"ref": pull["base"], "label": f"acme:{pull['base']}"},
        }

    def _gh_ref(self, branch: str) -> httpx.Response:
        if branch not in self.branches:
            return self._json(
                404, {"message": "Not Found", "documentation_url": "https://docs.github.com/rest"}
            )
        sha = self.branches[branch]
        return self._json(
            200,
            {
                "ref": f"refs/heads/{branch}",
                "node_id": "REF_x",
                "url": f"https://api.github.com/repos/acme/gitops/git/refs/heads/{branch}",
                "object": {
                    "type": "commit",
                    "sha": sha,
                    "url": f"https://api.github.com/repos/acme/gitops/git/commits/{sha}",
                },
            },
        )

    def _files_at(self, ref: str) -> tuple[str, dict[str, str]] | None:
        sha = ref if ref in self.commits else self.branches.get(ref, "")
        files = self.commits.get(sha)
        return (sha, files) if files is not None else None

    def _is_dir(self, path: str) -> bool:
        return path == "" or any(p.startswith(path + "/") for files in self.commits.values() for p in files)

    @staticmethod
    def tree_sha(commit: str, folder: str) -> str:
        return _sha("tree", commit, folder)

    def _gh_listing(self, path: str, ref: str) -> httpx.Response:
        """GET /contents/{dir}: the directory's entries (files and directories, not recursive)."""
        found = self._files_at(ref)
        if found is None:
            return self._json(404, {"message": "Not Found"})
        commit, files = found
        prefix = path + "/" if path else ""
        children: dict[str, dict[str, Any]] = {}
        for p, text in files.items():
            if not p.startswith(prefix):
                continue
            name, _, below = p[len(prefix) :].partition("/")
            full = prefix + name
            if below:
                children[name] = {
                    "type": "dir",
                    "name": name,
                    "path": full,
                    "sha": self.tree_sha(commit, full),
                }
            else:
                children[name] = {
                    "type": "file",
                    "name": name,
                    "path": full,
                    "sha": self.blob_sha(text),
                    "size": len(text.encode()),
                }
        if not children:
            return self._json(404, {"message": "Not Found"})
        return self._json(200, [children[n] for n in sorted(children)])

    def _gh_tree(self, sha: str) -> httpx.Response:
        files = self.commits.get(sha)
        if files is None:  # a directory's own tree: its entries relative to it
            for commit, all_files in self.commits.items():
                folders = {"/".join(p.split("/")[:i]) for p in all_files for i in range(1, p.count("/") + 1)}
                folder = next((f for f in folders if self.tree_sha(commit, f) == sha), None)
                if folder is not None:
                    files = {
                        p[len(folder) + 1 :]: t for p, t in all_files.items() if p.startswith(folder + "/")
                    }
                    break
        if files is None:
            return self._json(404, {"message": "Not Found"})
        tree: list[dict[str, Any]] = []
        dirs = sorted({"/".join(p.split("/")[:i]) for p in files for i in range(1, p.count("/") + 1)})
        tree += [{"path": d, "mode": "040000", "type": "tree", "sha": _sha("tree", d)} for d in dirs]
        tree += [
            {"path": p, "mode": "100644", "type": "blob", "sha": self.blob_sha(t), "size": len(t.encode())}
            for p, t in sorted(files.items())
        ]
        return self._json(
            200, {"sha": sha, "url": "https://api.github.com/x", "tree": tree, "truncated": False}
        )

    def _gh_contents(self, path: str, ref: str) -> httpx.Response:
        files = self.commits.get(ref) or self.commits.get(self.branches.get(ref, ""), None)
        path = self.symlinks.get(path, path)  # followed to a file: the answer names the target
        if files is None or path not in files:
            return self._json(404, {"message": "Not Found"})
        text = files[path]
        encoded = base64.b64encode(text.encode()).decode()
        content = "\n".join(encoded[i : i + 60] for i in range(0, len(encoded), 60)) + "\n"
        return self._json(
            200,
            {
                "type": "file",
                "encoding": "base64",
                "size": len(text.encode()),
                "name": path.rsplit("/", 1)[-1],
                "path": path,
                "content": content,
                "sha": self.blob_sha(text),
                "url": f"https://api.github.com/repos/acme/gitops/contents/{path}?ref={ref}",
                "html_url": f"https://github.com/acme/gitops/blob/{ref}/{path}",
            },
        )

    def _gh_create_ref(self, body: Mapping[str, Any]) -> httpx.Response:
        name = str(body["ref"]).removeprefix("refs/heads/")
        if name in self.branches:
            return self._json(422, {"message": "Reference already exists"})
        self.branches[name] = str(body["sha"])
        return self._json(201, {"ref": body["ref"], "object": {"sha": body["sha"], "type": "commit"}})

    def _gh_put(self, path: str, body: Mapping[str, Any]) -> httpx.Response:
        branch = str(body["branch"])
        files = dict(self.commits[self.branches[branch]])
        if path in files and body.get("sha") != self.blob_sha(files[path]):
            return self._json(409, {"message": f"{path} does not match {body.get('sha')}"})
        files[path] = base64.b64decode(body["content"]).decode()
        sha = _sha("commit", branch, str(body["message"]), files[path])
        self.commits[sha] = files
        self.branches[branch] = sha
        return self._json(
            200,
            {
                "content": {"path": path, "sha": self.blob_sha(files[path])},
                "commit": {"sha": sha, "message": body["message"]},
            },
        )

    def _gh_find(self, params: Mapping[str, str]) -> httpx.Response:
        owner, _, branch = params.get("head", "").partition(":")
        assert owner == "acme"
        return self._json(200, [self._gh_pull(p) for p in self.pulls if p["head"] == branch])

    def _gh_open(self, body: Mapping[str, Any]) -> httpx.Response:
        pull = {
            "number": len(self.pulls) + 1,
            "head": body["head"],
            "base": body["base"],
            "title": body["title"],
            "body": body["body"],
            "state": "open",
            "merged": False,
        }
        self.pulls.append(pull)
        return self._json(201, self._gh_pull(pull))

    def _gh_get(self, number: int) -> httpx.Response:
        for pull in self.pulls:
            if pull["number"] == number:
                return self._json(200, self._gh_pull(pull))
        return self._json(404, {"message": "Not Found"})

    # ------------------------------------------------------------ GitLab REST v4

    def _route_gitlab(self, method: str, s: list[str]) -> tuple[str, Any]:
        # /api/v4/projects/{url-encoded path}/...
        assert s[:4] == ["api", "v4", "projects", "platform/clusters/gitops"], s
        rest = s[4:]
        if method == "GET" and rest[:2] == ["repository", "branches"]:
            return "get_branch", lambda p, b: self._gl_branch(rest[2])
        if method == "GET" and rest == ["repository", "tree"]:
            return "list_tree", lambda p, b: self._gl_tree(p)
        if method == "GET" and rest[:2] == ["repository", "files"]:
            return "get_file", lambda p, b: self._gl_file(rest[2], p.get("ref", self.base))
        if method == "POST" and rest == ["repository", "branches"]:
            return "create_branch", lambda p, b: self._gl_create_branch(p)
        if method == "PUT" and rest[:2] == ["repository", "files"]:
            return "commit_file", lambda p, b: self._gl_put(rest[2], b)
        if method == "GET" and rest == ["merge_requests"]:
            return "find_pull_request", lambda p, b: self._gl_find(p)
        if method == "POST" and rest == ["merge_requests"]:
            return "open_pull_request", lambda p, b: self._gl_open(b)
        if method == "GET" and rest[:1] == ["merge_requests"] and len(rest) == 2:
            return "get_pull_request", lambda p, b: self._gl_get(int(rest[1]))
        raise AssertionError(f"unexpected GitLab request {method} {s}")

    def _gl_mr(self, pull: Mapping[str, Any]) -> dict[str, Any]:
        n = pull["number"]
        state = "merged" if pull["merged"] else ("opened" if pull["state"] == "open" else "closed")
        return {
            "id": 5000 + n,
            "iid": n,
            "project_id": 42,
            "title": pull["title"],
            "description": pull["body"],
            "state": state,
            "source_branch": pull["head"],
            "target_branch": pull["base"],
            "web_url": f"https://gitlab.example.com/platform/clusters/gitops/-/merge_requests/{n}",
        }

    def _gl_branch(self, name: str) -> httpx.Response:
        if name not in self.branches:
            return self._json(404, {"message": "404 Branch Not Found"})
        sha = self.branches[name]
        return self._json(
            200,
            {
                "name": name,
                "merged": False,
                "protected": name == self.base,
                "commit": {"id": sha, "short_id": sha[:8], "title": "x"},
            },
        )

    def _gl_tree(self, params: Mapping[str, str]) -> httpx.Response:
        files = self.commits.get(params["ref"]) or self.commits.get(self.branches.get(params["ref"], ""), {})
        under = params.get("path", "").strip("/")
        entries = [
            {
                "id": self.blob_sha(t),
                "name": p.rsplit("/", 1)[-1],
                "type": "blob",
                "path": p,
                "mode": "100644",
            }
            for p, t in sorted(files.items())
            if not under or p.startswith(under + "/")
        ]
        per_page, page = int(params.get("per_page", "20")), int(params.get("page", "1"))
        chunk = entries[(page - 1) * per_page : page * per_page]
        more = page * per_page < len(entries)
        return self._json(
            200,
            chunk,
            {"X-Page": str(page), "X-Next-Page": str(page + 1) if more else "", "X-Per-Page": str(per_page)},
        )

    def _gl_file(self, path: str, ref: str) -> httpx.Response:
        sha = ref if ref in self.commits else self.branches.get(ref, "")
        files = self.commits.get(sha)
        if files is None or path not in files:
            return self._json(404, {"message": "404 File Not Found"})
        text = files[path]
        return self._json(
            200,
            {
                "file_name": path.rsplit("/", 1)[-1],
                "file_path": path,
                "size": len(text.encode()),
                "encoding": "base64",
                "content": base64.b64encode(text.encode()).decode(),
                "content_sha256": hashlib.sha256(text.encode()).hexdigest(),
                "ref": ref,
                "blob_id": self.blob_sha(text),
                "commit_id": sha,
                "last_commit_id": sha,
            },
        )

    def _gl_create_branch(self, params: Mapping[str, str]) -> httpx.Response:
        name = params["branch"]
        if name in self.branches:
            return self._json(400, {"message": "Branch already exists"})
        self.branches[name] = params["ref"]
        return self._json(201, {"name": name, "commit": {"id": params["ref"]}})

    def _gl_put(self, path: str, body: Mapping[str, Any]) -> httpx.Response:
        branch = str(body["branch"])
        files = dict(self.commits[self.branches[branch]])
        assert body.get("encoding") == "base64"
        files[path] = base64.b64decode(body["content"]).decode()
        sha = _sha("commit", branch, str(body["commit_message"]), files[path])
        self.commits[sha] = files
        self.branches[branch] = sha
        return self._json(200, {"file_path": path, "branch": branch})

    def _gl_find(self, params: Mapping[str, str]) -> httpx.Response:
        return self._json(
            200, [self._gl_mr(p) for p in self.pulls if p["head"] == params.get("source_branch")]
        )

    def _gl_open(self, body: Mapping[str, Any]) -> httpx.Response:
        pull = {
            "number": len(self.pulls) + 1,
            "head": body["source_branch"],
            "base": body["target_branch"],
            "title": body["title"],
            "body": body["description"],
            "state": "open",
            "merged": False,
        }
        self.pulls.append(pull)
        return self._json(201, self._gl_mr(pull))

    def _gl_get(self, number: int) -> httpx.Response:
        for pull in self.pulls:
            if pull["number"] == number:
                return self._json(200, self._gl_mr(pull))
        return self._json(404, {"message": "404 Not found"})
