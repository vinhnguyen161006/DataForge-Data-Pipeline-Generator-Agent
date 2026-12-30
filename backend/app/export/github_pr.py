"""Open a pull request with the exported files through the GitHub Git Data API (FR-19)."""

from typing import Any

import httpx
from pydantic import BaseModel

GITHUB_API = "https://api.github.com"
EXECUTABLE_MODE = "100755"
FILE_MODE = "100644"


class PullRequestError(RuntimeError):
    """GitHub refused the request, or the branch already holds something else."""


class PullRequestTarget(BaseModel):
    owner: str
    repo: str
    base_branch: str = "main"
    head_branch: str


async def _call(
    client: httpx.AsyncClient, method: str, path: str, body: dict[str, Any] | None = None
) -> Any:
    response = await client.request(method, path, json=body)
    if response.is_error:
        raise PullRequestError(f"GitHub answered {response.status_code} to {method} {path}")
    return response.json()


async def _branch_commit(client: httpx.AsyncClient, branch: str) -> str | None:
    response = await client.get(f"git/ref/heads/{branch}")
    if response.status_code == httpx.codes.NOT_FOUND:
        return None
    if response.is_error:
        raise PullRequestError(f"GitHub answered {response.status_code} for branch {branch}")
    return str(response.json()["object"]["sha"])


async def _tree_with_files(
    client: httpx.AsyncClient, commit: str, files: dict[str, bytes]
) -> tuple[str, str]:
    """Return (tree of the commit, tree of the commit with the files written over it)."""
    current = (await _call(client, "GET", f"git/commits/{commit}"))["tree"]["sha"]
    entries = [
        {
            "path": path,
            "mode": EXECUTABLE_MODE if path.endswith(".sh") else FILE_MODE,
            "type": "blob",
            "content": content.decode("utf-8"),
        }
        for path, content in files.items()
    ]
    tree = await _call(client, "POST", "git/trees", {"base_tree": current, "tree": entries})
    return current, tree["sha"]


async def open_pull_request(
    token: str,
    target: PullRequestTarget,
    files: dict[str, bytes],
    title: str,
    body: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """Commit the files to a new branch and open a pull request; never merge it.

    A retry finds the branch and the pull request it already made. A branch with other
    content is left alone, because it may hold somebody's work.
    """
    async with httpx.AsyncClient(
        base_url=f"{GITHUB_API}/repos/{target.owner}/{target.repo}/",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        timeout=60.0,
        transport=transport,
    ) as client:
        head = await _branch_commit(client, target.head_branch)
        if head is not None:
            current, wanted = await _tree_with_files(client, head, files)
            if current != wanted:
                raise PullRequestError(
                    f"Branch {target.head_branch} already exists with other content"
                )
        else:
            base = await _branch_commit(client, target.base_branch)
            if base is None:
                raise PullRequestError(f"Base branch {target.base_branch} does not exist")
            _, tree = await _tree_with_files(client, base, files)
            commit = await _call(
                client, "POST", "git/commits", {"message": title, "tree": tree, "parents": [base]}
            )
            reference = {"ref": f"refs/heads/{target.head_branch}", "sha": commit["sha"]}
            await _call(client, "POST", "git/refs", reference)
        query = f"pulls?state=open&head={target.owner}:{target.head_branch}"
        opened = await _call(client, "GET", f"{query}&base={target.base_branch}")
        if opened:
            return str(opened[0]["html_url"])
        created = await _call(
            client,
            "POST",
            "pulls",
            {
                "title": title,
                "body": body,
                "head": target.head_branch,
                "base": target.base_branch,
            },
        )
        return str(created["html_url"])
