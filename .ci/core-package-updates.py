import base64
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import yaml


BRANCH = "automation/core-package-updates"
TITLE = "chore: update APM packages"
IDENTITY_FIELDS = (
    "repo_url", "virtual_path", "alias", "version", "resolved_commit",
    "resolved_ref", "resolved_tag", "resolved_hash", "content_hash",
)
DEPLOYED_PREFIXES = (
    ".agents/", ".claude/", ".github/agents/", ".github/instructions/",
    ".github/prompts/", ".github/skills/",
)


def run(*command):
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=600).stdout


def git(*args):
    return run("git", *args).strip()


def load_lockfile():
    data = yaml.safe_load(Path("apm.lock.yaml").read_text())
    rows = data.get("dependencies") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("apm.lock.yaml must contain a dependencies list")
    return data


def dependencies(data):
    return sorted(
        [json.dumps({key: row.get(key) for key in IDENTITY_FIELDS}, sort_keys=True) for row in data["dependencies"]]
    )


def deployed_paths(data):
    paths = list(data.get("local_deployed_files", []))
    for row in data["dependencies"]:
        paths.extend(row.get("deployed_files", []))
    paths.extend(
        row["value"] for row in data.get("deployments", [])
        if row.get("kind") == "project-relative"
    )
    if not all(isinstance(path, str) for path in paths):
        raise ValueError("Lockfile deployment paths must be strings")
    return tuple(path.rstrip("/") for path in paths)


def api(url, token, provider, method="GET", body=None):
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    headers["Authorization" if provider == "github" else "PRIVATE-TOKEN"] = (
        f"Bearer {token}" if provider == "github" else token
    )
    request = Request(
        url, data=json.dumps(body).encode() if body is not None else None,
        headers=headers, method=method,
    )
    try:
        with urlopen(request, timeout=30) as response:
            return json.load(response)
    except HTTPError as exc:
        raise RuntimeError(f"Request API failed: HTTP {exc.code} ({method})") from None


def publish(config, summary):
    provider = config["provider"]
    remote = "origin"
    if provider == "github":
        token = os.environ["GH_TOKEN"]
        base = os.environ["CORE_APM_DEFAULT_BRANCH"]
        repository = os.environ["GITHUB_REPOSITORY"]
        endpoint = f'{os.environ["GITHUB_API_URL"]}/repos/{repository}/pulls'
        query = {"state": "open", "head": f"{repository.split('/')[0]}:{BRANCH}", "base": base}
        body = {"title": TITLE, "body": summary, "head": BRANCH, "base": base}
    else:
        token = os.environ["CORE_APM_TOKEN"]
        base = os.environ["CI_DEFAULT_BRANCH"]
        endpoint = f'{os.environ["CI_API_V4_URL"]}/projects/{os.environ["CI_PROJECT_ID"]}/merge_requests'
        query = {"state": "opened", "source_branch": BRANCH, "target_branch": base}
        body = {
            "title": TITLE, "description": summary, "source_branch": BRANCH,
            "target_branch": base, "remove_source_branch": True,
        }
        # Authenticate pushes without putting credentials in a URL or command.
        credential = base64.b64encode(f"oauth2:{token}".encode()).decode()
        count = int(os.environ.get("GIT_CONFIG_COUNT", "0"))
        os.environ[f"GIT_CONFIG_KEY_{count}"] = f'http.{os.environ["CI_SERVER_URL"]}/.extraheader'
        os.environ[f"GIT_CONFIG_VALUE_{count}"] = f"Authorization: Basic {credential}"
        os.environ["GIT_CONFIG_COUNT"] = str(count + 1)
        git("remote", "set-url", remote, f'{os.environ["CI_PROJECT_URL"]}.git')

    if not base or base == BRANCH:
        raise ValueError("The package-update branch must not be the default branch")
    existing = api(f"{endpoint}?{urlencode(query)}", token, provider)
    if not isinstance(existing, list):
        raise ValueError("Request API did not return a list")
    remote_ref = f"refs/heads/{BRANCH}"
    previous = git("ls-remote", "--heads", remote, remote_ref).split()
    expected = previous[0] if previous else ""
    git("switch", "-c", BRANCH)
    git("config", "user.name", "Core package updates")
    git("config", "user.email", "core-package-updates@users.noreply.github.com")
    git("commit", "-m", TITLE)
    git("push", f"--force-with-lease={remote_ref}:{expected}", remote, f"HEAD:{remote_ref}")
    if existing:
        number = existing[0]["number" if provider == "github" else "iid"]
        result = api(
            f"{endpoint}/{number}", token, provider,
            "PATCH" if provider == "github" else "PUT",
            {key: value for key, value in body.items() if key in ("title", "body", "description")},
        )
    else:
        result = api(endpoint, token, provider, "POST", body)
    print(json.dumps({"status": "updated", "url": result["html_url" if provider == "github" else "web_url"]}))


def main():
    config = json.loads(Path(".ci/core-package-updates.json").read_text())
    if git("status", "--porcelain"):
        raise ValueError("The update job requires a clean checkout")
    git("ls-files", "--error-unmatch", "apm.yml", "apm.lock.yaml")
    before = dependencies(load_lockfile())
    manifest = yaml.safe_load(Path("apm.yml").read_text())
    if not isinstance(manifest, dict):
        raise ValueError("apm.yml must contain a mapping")
    targets = manifest.get("targets", [])
    if not isinstance(targets, list) or not all(isinstance(target, str) for target in targets):
        raise ValueError("apm.yml targets must be a list of strings")
    targets = list(dict.fromkeys([*targets, config["target"]]))
    for marketplace in config["marketplaces"]:
        command = ["apm", "marketplace", "add", marketplace["source"], "--name", marketplace["name"]]
        if marketplace["ref"]:
            command.extend(["--ref", marketplace["ref"]])
        run(*command)
        run("apm", "marketplace", "update", marketplace["name"])
    run("apm", "update", "--yes", "--target", ",".join(targets))
    lockfile = load_lockfile()
    after = dependencies(lockfile)
    if before == after:
        print(json.dumps({"status": "unchanged"}))
        return
    changed = run("git", "diff", "--name-only", "-z").split("\0")
    untracked = run("git", "ls-files", "--others", "--exclude-standard", "-z").split("\0")
    deployed = deployed_paths(lockfile)
    paths = {path for path in changed if path}
    paths.update(
        path for path in untracked
        if path.startswith(DEPLOYED_PREFIXES) or path in ("AGENTS.md", "CLAUDE.md")
        or any(path == root or path.startswith(root + "/") for root in deployed)
    )
    paths = {
        path for path in paths
        if not set(Path(path).parts) & {"apm_modules", ".apm-local", "__pycache__", ".cache", ".env"}
        and not Path(path).name.startswith(".env.")
    }
    git("add", "--", *sorted(paths))
    if not git("diff", "--cached", "--name-only"):
        raise ValueError("Package refs changed but no package files could be staged")
    old = set(before)
    new = set(after)
    summary = (
        "Installed APM package updates:\n\nPrevious package refs:\n"
        + "\n".join(f"- `{row}`" for row in before if row not in new)
        + "\n\nNew package refs:\n"
        + "\n".join(f"- `{row}`" for row in after if row not in old)
    )
    publish(config, summary)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError, URLError, yaml.YAMLError) as exc:
        if isinstance(exc, subprocess.CalledProcessError):
            message = exc.stderr.strip() or exc.stdout.strip() or f"Command exited with status {exc.returncode}"
        else:
            message = str(exc)
        print(json.dumps({"status": "error", "error": message}), file=sys.stderr)
        sys.exit(1)
