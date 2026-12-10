"""Skill source parsing and the GitHub provider.

No user-supplied command is ever handed to a shell. Commands are tokenised
with :mod:`shlex`, only an explicit allowlist of prefixes/flags is accepted,
and imports are fetched through controlled HTTPS requests.
"""

from __future__ import annotations

import ipaddress
import os
import re
import shlex
import socket
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from app.core.config import get_settings
from app.core.exceptions import ValidationError
from app.modules.skill.store import (
    SkillStore,
    extract_archive,
    safe_component,
    strip_single_root,
    validate_relative_path,
)

REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
REF_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/~^:-]{0,199}$")
SKILL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{1,119}$")
SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
GITHUB_HOSTS = {"github.com", "www.github.com"}
GITHUB_API = "https://api.github.com"
CODELOAD = "https://codeload.github.com"
SHELL_META = set(";|&<>`$()\\\n\r\t")
# Some local DNS proxies use this benchmarking range as fake-IP for public
# hosts. It is only tolerated for the fixed GitHub provider hostnames.
BENCHMARK_NET = ipaddress.ip_network("198.18.0.0/15")
ALLOWED_COMMAND_PREFIXES = (
    ("npx", "skills", "add"),
    ("npx", "-y", "skills", "add"),
    ("npx", "--yes", "skills", "add"),
)


class SourceParseError(ValidationError):
    code = "skill_source_invalid"


@dataclass(frozen=True)
class SourceSpec:
    source_type: str  # github | zip
    repository: str = ""
    ref: str | None = None
    subpath: str | None = None
    tree_path: str | None = None
    tree_kind: str | None = None
    selected_skills: tuple[str, ...] = ()
    origin: str = ""
    command: str | None = None
    filename: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_type": self.source_type,
            "repository": self.repository,
            "ref": self.ref,
            "subpath": self.subpath,
            "selected_skills": list(self.selected_skills),
            "origin": self.origin,
            "filename": self.filename,
            "command": self.command,
        }


@dataclass(frozen=True)
class ResolvedSource:
    spec: SourceSpec
    commit_sha: str
    ref: str
    subpath: str | None = None
    resolution: dict[str, Any] = field(default_factory=dict)


def _validate_selected(values: list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
    if not values:
        return ()
    result: list[str] = []
    for value in values:
        name = (value or "").strip()
        if not name or not SKILL_NAME_PATTERN.match(name):
            raise SourceParseError(f"--skill 的技能名称无效：{value!r}")
        if name not in result:
            result.append(name)
    return tuple(result)


def parse_command(command: str) -> SourceSpec:
    raw = (command or "").strip()
    if not raw:
        raise SourceParseError("命令不能为空")
    if any(char in raw for char in SHELL_META):
        raise SourceParseError("不允许使用 Shell 运算符和控制字符")
    try:
        tokens = shlex.split(raw, posix=True)
    except ValueError as exc:
        raise SourceParseError(f"命令引号无效：{exc}") from exc
    prefix = None
    for candidate in ALLOWED_COMMAND_PREFIXES:
        if tuple(tokens[: len(candidate)]) == candidate:
            prefix = candidate
            break
    if prefix is None:
        raise SourceParseError("仅接受 'npx skills add ...' 命令")
    rest = tokens[len(prefix) :]
    if not rest:
        raise SourceParseError("命令缺少仓库目标")
    target: str | None = None
    selected: list[str] = []
    ref: str | None = None
    subpath: str | None = None
    index = 0
    while index < len(rest):
        token = rest[index]
        if token in {"--skill", "--ref", "--subpath"}:
            if index + 1 >= len(rest):
                raise SourceParseError(f"{token} 需要一个值")
            value = rest[index + 1]
            if token == "--skill":
                selected.append(value)
            elif token == "--ref":
                ref = value
            else:
                subpath = value
            index += 2
            continue
        if token.startswith("--skill=") or token.startswith("--ref=") or token.startswith("--subpath="):
            key, _, value = token.partition("=")
            if not value:
                raise SourceParseError(f"{key} 需要一个值")
            if key == "--skill":
                selected.append(value)
            elif key == "--ref":
                ref = value
            else:
                subpath = value
            index += 1
            continue
        if token.startswith("-"):
            raise SourceParseError(f"未知选项：{token}")
        if target is not None:
            raise SourceParseError("命令包含多个目标")
        target = token
        index += 1
    if target is None:
        raise SourceParseError("命令缺少仓库目标")
    spec = parse_address(target, ref=ref, subpath=subpath, selected=selected)
    return SourceSpec(**{**spec.__dict__, "command": raw})


def parse_address(
    address: str,
    *,
    ref: str | None = None,
    subpath: str | None = None,
    selected: list[str] | tuple[str, ...] | None = None,
    source_type: str = "github",
    filename: str = "",
) -> SourceSpec:
    raw = (address or "").strip()
    if not raw:
        raise SourceParseError("来源地址不能为空")
    if source_type == "zip":
        return SourceSpec(
            source_type="zip",
            selected_skills=_validate_selected(selected),
            origin=filename or raw,
            filename=filename,
        )
    if source_type != "github":
        raise SourceParseError(f"不支持的来源类型：{source_type}")
    if ref is not None and ref and not REF_PATTERN.match(ref):
        raise SourceParseError(f"无效的 git ref：{ref!r}")
    if subpath is not None and subpath:
        subpath = validate_relative_path(subpath)
    parsed = urllib.parse.urlparse(raw)
    tree_path = None
    tree_kind = None
    if parsed.scheme or parsed.netloc:
        if parsed.scheme != "https" or (parsed.hostname or "").lower() not in GITHUB_HOSTS:
            raise SourceParseError("仅支持公开的 https://github.com URL")
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) < 2:
            raise SourceParseError("GitHub URL 必须包含所有者和仓库")
        owner, repo = parts[0], parts[1].removesuffix(".git")
        if len(parts) > 2:
            kind = parts[2]
            if kind not in {"tree", "blob"} or len(parts) < 4:
                raise SourceParseError("不支持的 GitHub URL 路径")
            tree_kind = kind
            tree_path = "/".join(parts[3:])
            origin = f"https://github.com/{owner}/{repo}"
        else:
            origin = f"https://github.com/{owner}/{repo}"
    else:
        if not REPO_PATTERN.match(raw):
            raise SourceParseError("仓库必须形如 owner/repo")
        owner, repo = raw.split("/", 1)
        origin = f"https://github.com/{owner}/{repo}"
    if tree_kind == "blob" and not (tree_path or "").endswith("SKILL.md"):
        raise SourceParseError("GitHub blob URL 必须指向 SKILL.md 文件")
    return SourceSpec(
        source_type="github",
        repository=f"{owner}/{repo}",
        ref=ref,
        subpath=subpath,
        tree_path=tree_path,
        tree_kind=tree_kind,
        selected_skills=_validate_selected(selected),
        origin=origin,
    )


def parse_source_payload(payload: dict[str, Any]) -> SourceSpec:
    command = payload.get("command")
    if command:
        return parse_command(str(command))
    source_type = str(payload.get("source_type") or "github")
    address = payload.get("url") or payload.get("repository") or ""
    return parse_address(
        str(address),
        ref=payload.get("ref"),
        subpath=payload.get("subpath"),
        selected=payload.get("selected_skills") or (),
        source_type=source_type,
    )


def assert_public_host(host: str, *, allow_benchmark: bool = False) -> None:
    """Reject loopback/private/link-local/metadata targets (SSRF guard)."""

    host = (host or "").strip().lower()
    if not host:
        raise SourceParseError("来源主机不能为空")
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise SourceParseError(f"无法解析来源主机 {host!r}：{exc}") from exc
    if not infos:
        raise SourceParseError(f"无法解析来源主机 {host!r}")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if allow_benchmark and ip in BENCHMARK_NET:
            continue
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise SourceParseError(f"来源主机 {host!r} 解析为非公网地址")


def assert_provider_host(host: str) -> None:
    """Fixed GitHub provider hosts only; tolerates fake-IP proxy DNS."""

    if (host or "").lower() not in GITHUB_HOSTS | {"api.github.com", "codeload.github.com"}:
        raise SourceParseError(f"已阻止的服务商主机：{host!r}")
    assert_public_host(host, allow_benchmark=True)


class GitHubProvider:
    """Fetch public GitHub repositories as immutable commit archives."""

    API = GITHUB_API
    CODELOAD = CODELOAD

    def __init__(self, *, store: SkillStore | None = None) -> None:
        self.store = store or SkillStore()

    async def resolve(self, spec: SourceSpec) -> ResolvedSource:
        if spec.source_type != "github":
            raise SourceParseError("GitHubProvider 仅接受 github 来源")
        repository = spec.repository
        if not REPO_PATTERN.match(repository):
            raise SourceParseError("无效的 GitHub 仓库")
        ref = spec.ref
        subpath = spec.subpath
        if spec.tree_path:
            if ref:
                # Explicit ref: the remainder of a tree URL is the subpath.
                if subpath is None and spec.tree_path:
                    prefix = f"{ref.rstrip('/')}/"
                    subpath = (
                        spec.tree_path[len(prefix) :]
                        if spec.tree_path.startswith(prefix)
                        else spec.tree_path
                    )
            else:
                ref, tree_subpath = await self._resolve_tree_ref(repository, spec.tree_path)
                subpath = subpath or tree_subpath
            if spec.tree_kind == "blob":
                subpath = str(Path(subpath or "").parent).replace("\\", "/").strip(".")
                subpath = subpath or ""
        commit = await self._commit(repository, ref or "HEAD")
        return ResolvedSource(
            spec=spec,
            commit_sha=commit["sha"],
            ref=ref or commit.get("ref") or "HEAD",
            subpath=subpath or None,
            resolution={
                "repository": repository,
                "commit_sha": commit["sha"],
                "ref": ref or "HEAD",
                "subpath": subpath or None,
            },
        )

    async def download(self, resolved: ResolvedSource, destination: Path) -> Path:
        repository = resolved.spec.repository
        sha = resolved.commit_sha
        if not SHA_PATTERN.match(sha):
            raise SourceParseError("解析出的提交 SHA 无效")
        owner, repo = repository.split("/", 1)
        cache_dir = (
            self.store.root
            / "cache"
            / "github"
            / safe_component(owner, what="所有者")
            / safe_component(repo, what="仓库")
        )
        cache_dir.mkdir(parents=True, exist_ok=True)
        archive_path = cache_dir / f"{sha}.tar.gz"
        max_bytes = get_settings().skill_package_max_mb * 1024 * 1024
        if not archive_path.is_file() or archive_path.stat().st_size == 0:
            url = f"{self.CODELOAD}/{owner}/{repo}/tar.gz/{sha}"
            data = await self._download_bytes(url, max_bytes)
            temp = archive_path.with_suffix(f".{os.getpid()}.tmp")
            temp.write_bytes(data)
            os.replace(temp, archive_path)
        unpacked = destination / "unpacked"
        unpacked.mkdir(parents=True, exist_ok=True)
        extract_archive(
            archive_path.read_bytes(),
            f"{repo}-{sha}.tar.gz",
            unpacked,
            skip_symlinks=True,
        )
        root = strip_single_root(unpacked)
        target = destination / "source"
        os.replace(root, target)
        return target

    async def _commit(self, repository: str, ref: str) -> dict[str, Any]:
        quoted = urllib.parse.quote(ref, safe="")
        url = f"{self.API}/repos/{repository}/commits/{quoted}"
        return await self._get_json(url)

    async def _resolve_tree_ref(self, repository: str, tree_path: str) -> tuple[str, str]:
        segments = [segment for segment in tree_path.strip("/").split("/") if segment]
        if not segments:
            raise SourceParseError("GitHub tree URL 缺少 ref")
        # Branch names may contain slashes: try the longest valid ref first and
        # let the remainder become the subpath.
        for index in range(len(segments), 0, -1):
            candidate = "/".join(segments[:index])
            try:
                await self._commit(repository, candidate)
            except ValidationError:
                continue
            return candidate, "/".join(segments[index:])
        raise SourceParseError(
            "无法解析 tree/blob URL 的 ref；当分支名包含 '/' 时，请显式传入 ref 和子路径"
        )

    async def _get_json(self, url: str) -> dict[str, Any]:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() not in {
            "api.github.com",
            "codeload.github.com",
        }:
            raise SourceParseError("已阻止非 GitHub 服务商 URL")
        assert_provider_host(parsed.hostname or "")
        async with httpx.AsyncClient(
            timeout=get_settings().skill_download_timeout_seconds,
            follow_redirects=False,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "enterprise-agent-platform-skill-import",
            },
        ) as client:
            response = await client.get(url)
        if response.status_code != 200:
            raise SourceParseError(
                f"GitHub API 请求失败（{response.status_code}）：{parsed.path}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise SourceParseError("GitHub API 返回了无效的 JSON") from exc
        if not isinstance(payload, dict) or not payload.get("sha"):
            raise SourceParseError("GitHub API 响应缺少提交 SHA")
        return payload

    async def _download_bytes(self, url: str, max_bytes: int) -> bytes:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() != "codeload.github.com":
            raise SourceParseError("已阻止非 GitHub 归档 URL")
        assert_provider_host(parsed.hostname or "")
        chunks: list[bytes] = []
        size = 0
        async with httpx.AsyncClient(
            timeout=get_settings().skill_download_timeout_seconds,
            follow_redirects=False,
            headers={"User-Agent": "enterprise-agent-platform-skill-import"},
        ) as client:
            async with client.stream("GET", url) as response:
                if response.status_code != 200:
                    raise SourceParseError(
                        f"GitHub 归档下载失败（{response.status_code}）"
                    )
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        raise SourceParseError(
                            f"技能归档超过 {max_bytes // (1024 * 1024)} MB 限制"
                        )
                    chunks.append(chunk)
        if not chunks:
            raise SourceParseError("GitHub 归档为空")
        return b"".join(chunks)


def detect_risks(files: list[tuple[str, bytes]], instructions: str) -> list[dict[str, str]]:
    """Static, advisory scan. It never claims a package is safe."""

    risks: list[dict[str, str]] = []
    scripts = [path for path, _ in files if path.startswith("scripts/")]
    if scripts:
        risks.append(
            {
                "code": "contains_scripts",
                "level": "medium",
                "message": f"技能包包含脚本（{len(scripts)} 个）；脚本不会被自动执行",
            }
        )
    lowered = instructions.casefold()
    patterns = {
        "shell_commands": ("curl ", "wget ", "bash ", "chmod ", "rm -rf", "powershell"),
        "code_execution": ("eval(", "exec(", "subprocess", "os.system", "child_process"),
        "prompt_injection": (
            "ignore previous instructions",
            "ignore all previous",
            "system prompt",
            "you are now",
        ),
        "secrets": ("openai_api_key", "aws_secret", "anthropic_api_key", "private key"),
        "network_access": ("http://", "https://"),
    }
    labels = {
        "shell_commands": "Shell 命令",
        "code_execution": "代码执行",
        "prompt_injection": "提示词注入",
        "secrets": "敏感凭据",
        "network_access": "网络访问",
    }
    for code, needles in patterns.items():
        if any(needle in lowered for needle in needles):
            level = "high" if code in {"code_execution", "prompt_injection", "secrets"} else "medium"
            risks.append(
                {
                    "code": code,
                    "level": level,
                    "message": f"指令中提到了{labels[code]}相关内容；启用前请先审查",
                }
            )
    return risks


def candidate_tree(package: Path) -> list[str]:
    entries: list[str] = []
    for directory, dirnames, filenames in os.walk(package):
        dirnames[:] = sorted(name for name in dirnames if name not in {".git", "__pycache__"})
        for filename in sorted(filenames):
            entries.append(Path(directory, filename).relative_to(package).as_posix())
    return entries
