from dataclasses import dataclass, field


@dataclass
class ManifestChange:
    path: str
    status: str
    base_content: str | None = field(repr=False)
    head_content: str | None = field(repr=False)
    previous_path: str | None = None


@dataclass
class PRContext:
    repo_full_name: str
    pr_number: int
    pr_url: str
    comments_url: str
    title: str
    body: str | None
    author: str
    base_branch: str
    head_branch: str
    additions: int
    deletions: int
    changed_files: int
    draft: bool
    diff: str
    base_sha: str = ""
    head_sha: str = ""
    manifest_changes: list[ManifestChange] = field(
        default_factory=list,
        repr=False,
    )
    manifests_loaded: bool = False
