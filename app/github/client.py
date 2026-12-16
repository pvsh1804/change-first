import hashlib
import re
from urllib.parse import quote

import httpx

from app.github.models import ManifestChange

GITHUB_API = "https://api.github.com"


class GitHubClient:
    def __init__(self, token: str) -> None:
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github.v3+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    async def fetch_diff(self, diff_url: str) -> str:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(
                diff_url,
                headers={**self._headers, "Accept": "application/vnd.github.v3.diff"},
                follow_redirects=True,
            )
            resp.raise_for_status()
            return resp.text

    async def post_comment(self, comments_url: str, body: str) -> None:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(comments_url, headers=self._headers, json={"body": body})
            resp.raise_for_status()


    async def fetch_pr_metadata(
        self, repo: str, pr_number: int
    ) -> dict:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(
                f"{GITHUB_API}/repos/{repo}/pulls/{pr_number}",
                headers=self._headers,
                follow_redirects=False,
            )
            response.raise_for_status()
            return response.json()

    async def fetch_file_at_ref(
        self, repo: str, path: str, sha: str
    ) -> bytes:
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError("Invalid commit SHA")

        encoded_path = quote(path, safe="/")

        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(
                f"{GITHUB_API}/repos/{repo}/contents/{encoded_path}",
                params={"ref": sha},
                headers={
                    **self._headers,
                    "Accept": "application/vnd.github.raw+json",
                },
                follow_redirects=False,
            )
            response.raise_for_status()

            if len(response.content) > 1024 * 1024:
                raise ValueError("Manifest exceeds size limit")

            return response.content

    async def fetch_manifest_changes(
        self,
        repo: str,
        pr_number: int,
        base_sha: str,
        head_sha: str,
    ) -> list[ManifestChange]:
        metadata = await self.fetch_pr_metadata(repo, pr_number)

        if (
            metadata["base"]["sha"] != base_sha
            or metadata["head"]["sha"] != head_sha
        ):
            raise ValueError("PR commits changed during retrieval")

        base_repo = metadata["base"]["repo"]["full_name"]
        head_repo = metadata["head"]["repo"]["full_name"]

        files = []
        page = 1

        async with httpx.AsyncClient(timeout=30) as client:
            while True:
                response = await client.get(
                    f"{GITHUB_API}/repos/{repo}/pulls/{pr_number}/files",
                    params={"per_page": 100, "page": page},
                    headers=self._headers,
                    follow_redirects=False,
                )
                response.raise_for_status()

                batch = response.json()
                files.extend(batch)

                if len(batch) < 100:
                    break

                if page >= 30:
                    break

                page += 1

        if len(files) != metadata["changed_files"]:
            raise ValueError("Incomplete changed-file listing")

        changes = []

        for item in files:
            path = item["filename"]
            status = item["status"]
            previous_path = item.get("previous_filename")

            base_path = previous_path or path

            base_yaml = base_path.lower().endswith(
                (".yaml", ".yml")
            )
            head_yaml = path.lower().endswith(
                (".yaml", ".yml")
            )

            if not base_yaml and not head_yaml:
                continue

            if status not in (
                "added", "modified", "removed", "renamed"
            ):
                raise ValueError(
                    f"Unsupported manifest change status: {status}"
                )

            base_content = None
            head_content = None

            if status != "added" and base_yaml:
                raw = await self.fetch_file_at_ref(
                    base_repo, base_path, base_sha
                )
                base_content = raw.decode("utf-8")

            if status != "removed" and head_yaml:
                raw = await self.fetch_file_at_ref(
                    head_repo, path, head_sha
                )

                blob = f"blob {len(raw)}\0".encode() + raw

                if hashlib.sha1(blob).hexdigest() != item["sha"]:
                    raise ValueError("Head manifest integrity mismatch")

                head_content = raw.decode("utf-8")

            changes.append(
                ManifestChange(
                    path=path,
                    status=status,
                    base_content=base_content,
                    head_content=head_content,
                    previous_path=previous_path,
                )
            )

        latest = await self.fetch_pr_metadata(repo, pr_number)

        if (
            latest["base"]["sha"] != base_sha
            or latest["head"]["sha"] != head_sha
        ):
            raise ValueError("PR changed during manifest retrieval")

        return changes
