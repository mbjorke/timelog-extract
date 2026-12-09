"""First-run setup without prompts: what is set up, and the first customer + project.

`gittan setup` asks questions in a terminal. A new person who opens the Gittan
web view should not need one, so this module answers the same two questions
for an app:

- :func:`onboarding_status`: is there a projects config, which projects and
  customers exist, is any project billable yet (its customer has an hourly
  rate), and which local GitHub clones could become a project.
- :func:`apply_first_customer`: create (or complete) one customer file and one
  project that bills to it, linking the chosen repos and words.

Both stay on this machine. Every save keeps a backup: the projects config gets
a timestamped sibling (as `gittan projects-set`), a customer file a copy under
``customers/.backup`` (as `gittan customers-set`).
"""

from __future__ import annotations

import copy
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from core.config import (
    apply_rule_to_project,
    as_list,
    backup_projects_config_if_exists,
    load_projects_config_payload,
    normalize_profile,
    save_projects_config_payload,
)
from core.customer_files import (
    SLUG_RE,
    Customer,
    CustomerChange,
    CustomerFileError,
    apply_change,
    customers_dir,
    load_customers,
    parse_customer,
    read_customer_text,
    write_customer,
)

MAX_NAME = 120
MAX_TERM = 120
MAX_REPOS = 40
# GitHub syntax only (no activity-text exclusions like docs/auth/report, which are valid repo names).
_GH_OWNER_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?$")
_GH_REPO_RE = re.compile(r"^[a-z0-9._][a-z0-9._-]{0,99}$")


class OnboardingError(ValueError):
    """A value the first-run setup will not save."""


def clean_name(raw: object, label: str) -> str:
    name = " ".join(str(raw or "").split())
    if not name or len(name) > MAX_NAME or name.startswith("-"):
        raise OnboardingError(f"{label} must be 1-{MAX_NAME} characters and not start with '-'")
    return name


def clean_term(raw: object) -> str:
    term = " ".join(str(raw or "").split()).lower()
    if not term or len(term) > MAX_TERM or term.startswith("-"):
        raise OnboardingError(f"a word to match must be 1-{MAX_TERM} characters and not start with '-'")
    if len(term) < 3:
        # "ab" would match half of everything Gittan reads.
        raise OnboardingError(f"{term!r} is too short to match on; use at least 3 characters")
    return term


def clean_repo(raw: object) -> str:
    slug = str(raw or "").strip().lower()
    for prefix in ("https://github.com/", "http://github.com/", "github.com/", "git@github.com:"):
        if slug.startswith(prefix):
            slug = slug[len(prefix):]
    slug = slug.rstrip("/").removesuffix(".git").rstrip("/")
    parts = slug.split("/")
    if len(parts) != 2 or len(slug) > 200:
        raise OnboardingError(f"{raw!r} is not a GitHub repo such as owner/name")
    owner, repo = parts
    if (
        not _GH_OWNER_RE.fullmatch(owner)
        or not _GH_REPO_RE.fullmatch(repo)
        or repo in (".", "..")
        or ".." in repo
    ):
        raise OnboardingError(f"{raw!r} is not a GitHub repo such as owner/name")
    return f"{owner}/{repo}"


def customer_slug(name: str) -> str:
    """File name for a new customer: "Åbo Konsult AB" -> "abo-konsult-ab"."""
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", folded).strip("-")[:64].strip("-")
    return slug if slug and SLUG_RE.fullmatch(slug) else "customer"


def _norm(value: object) -> str:
    return " ".join(str(value or "").split()).lower()


def _project_customer(profile: dict) -> str:
    return str(profile.get("customer", "")).strip() or str(profile.get("name", "")).strip()


def _find_customer(customers: list[Customer], name: str) -> Optional[Customer]:
    """The customer file this name already means: same display name or customer key.

    A generated file name is not proof: two different names can fold to the same
    slug (all non-Latin names become ``customer``), so a new name gets a new file.
    """
    wanted = _norm(name)
    for customer in customers:
        if _norm(customer.display_name) == wanted or any(_norm(k) == wanted for k in customer.customer_keys):
            return customer
    return None


def _terms(profile: dict) -> list[str]:
    """match_terms as a list; a hand-written "a, b" string is read as normalize_profile reads it."""
    return [t for t in as_list(profile.get("match_terms")) if isinstance(t, str) and t.strip()]


def _enabled(profile: dict) -> bool:
    return bool(profile.get("enabled", True))


# --- status -----------------------------------------------------------------


@dataclass(frozen=True)
class LocalRepo:
    name: str
    slug: str
    folder: str
    last_used: float


def _home_label(path: Path) -> str:
    try:
        return "~/" + str(path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def _last_used(repo: Path) -> float:
    stamps = []
    for name in ("index", "HEAD", "FETCH_HEAD"):
        try:
            stamps.append((repo / ".git" / name).stat().st_mtime)
        except OSError:
            continue
    return max(stamps, default=0.0)


def discover_local_repos(limit: int = MAX_REPOS) -> list[LocalRepo]:
    """GitHub clones under the usual code folders, most recently used first."""
    from core.git_project_bootstrap import _run_git, iter_workspace_git_repos, parse_github_origin

    found: dict[str, LocalRepo] = {}
    for path in iter_workspace_git_repos():
        parsed = parse_github_origin(_run_git(path, "remote", "get-url", "origin"))
        if parsed is None:
            continue
        owner, repo = parsed
        slug = f"{owner.strip().lower()}/{repo.strip().lower()}"
        item = LocalRepo(name=repo.strip(), slug=slug, folder=_home_label(path), last_used=_last_used(path))
        if slug not in found or item.last_used > found[slug].last_used:
            found[slug] = item
    return sorted(found.values(), key=lambda r: r.last_used, reverse=True)[:limit]


def _profile_link_terms(profile: dict) -> set[str]:
    terms = {_norm(t) for t in _terms(profile)}
    pname = _norm(profile.get("name", ""))
    # Mirror normalize_profile: project name matches unless match_terms is explicitly empty.
    if pname and (terms or "match_terms" not in profile):
        terms.add(pname)
    return terms


def _linked(slug: str, name: str, profiles: list[dict]) -> Optional[str]:
    """The project whose match terms already cover this repo, if any."""
    wanted_slug = _norm(slug)
    wanted_name = _norm(name)
    bare_match: Optional[str] = None
    for profile in profiles:
        if not _enabled(profile):
            continue  # reports skip a disabled project, so it claims nothing
        terms = _profile_link_terms(profile)
        project_name = str(profile.get("name", "")).strip()
        if wanted_slug in terms:
            return project_name
        if bare_match is None and wanted_name in terms:
            bare_match = project_name
    return bare_match


def onboarding_status(
    config_path: Path,
    data_dir: Optional[Path] = None,
    *,
    repos: Optional[Callable[[], list[LocalRepo]]] = discover_local_repos,
) -> dict:
    exists = config_path.is_file()
    problems: list[str] = []
    try:
        payload = load_projects_config_payload(config_path)
    except (OSError, ValueError) as exc:
        payload = {"projects": []}
        problems.append(f"{config_path.name}: {exc}")
    raw_projects = payload.get("projects", [])
    if not isinstance(raw_projects, list):
        problems.append(f"{config_path.name}: 'projects' must be a list")
        raw_projects = []
    profiles = [p for p in raw_projects if isinstance(p, dict) and str(p.get("name", "")).strip()]
    customers, customer_problems = load_customers(data_dir)
    problems.extend(customer_problems)

    rate_by_key: dict[str, Optional[float]] = {}
    for customer in customers:
        for key in customer.customer_keys:
            # Exact keys, as billing matches them: "ACME" does not bill to a key "Acme".
            rate_by_key.setdefault(key.strip(), customer.hourly_rate_eur)
    projects = []
    for profile in profiles:
        key = _project_customer(profile)
        projects.append(
            {
                "name": str(profile["name"]).strip(),
                "enabled": _enabled(profile),
                "customer": _project_customer(profile),
                "has_customer": key in rate_by_key,
                "hourly_rate_eur": rate_by_key.get(key),
            }
        )
    billable = [p for p in projects if p["enabled"] and p["hourly_rate_eur"]]
    local = []
    if repos is not None:
        for repo in repos():
            local.append(
                {
                    "name": repo.name,
                    "slug": repo.slug,
                    "folder": repo.folder,
                    "linked_to": _linked(repo.slug, repo.name, profiles),
                }
            )
    return {
        "config_path": str(config_path),
        "config_exists": exists,
        "projects": projects,
        "customers": [
            {"slug": c.slug, "display_name": c.display_name or c.slug, "hourly_rate_eur": c.hourly_rate_eur}
            for c in customers
        ],
        "repos": local,
        "problems": problems,
        # Ready = at least one project bills to a customer with an hourly rate, so
        # the week view shows customer hours instead of only "internal".
        "ready": bool(billable),
    }


# --- apply ------------------------------------------------------------------


@dataclass
class FirstCustomer:
    customer: str
    project: str
    hourly_rate_eur: Optional[float] = None
    repos: list[str] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)


def _merge(values: list[str], additions: list[str]) -> list[str]:
    merged = list(values)
    have = {_norm(v) for v in values}
    for value in additions:
        if _norm(value) not in have:
            have.add(_norm(value))
            merged.append(value)
    return merged


def apply_first_customer(
    request: FirstCustomer,
    config_path: Path,
    data_dir: Optional[Path] = None,
    *,
    dry_run: bool = False,
) -> dict:
    """Make the customer file and the project that bills to it. Safe to run again."""
    customer_name = clean_name(request.customer, "customer")
    project_name = clean_name(request.project or customer_name, "project")
    rate = request.hourly_rate_eur
    if rate is not None and not (0 < rate < 100_000 and round(rate, 2) == rate):
        raise OnboardingError("hourly rate must be above 0, below 100000, with at most 2 decimals")
    repos = [clean_repo(r) for r in request.repos]
    terms = [clean_term(t) for t in request.terms]
    if len(repos) > MAX_REPOS or len(terms) > MAX_REPOS:
        raise OnboardingError(f"at most {MAX_REPOS} repos and {MAX_REPOS} words")

    # 1. Project: create it, or point an existing one at this customer.
    config_existed = config_path.is_file()
    payload = load_projects_config_payload(config_path)
    if not isinstance(payload.get("projects"), list):
        raise OnboardingError(f"{config_path.name}: 'projects' must be a list")
    work = copy.deepcopy(payload)
    target = next(
        (p for p in work["projects"] if isinstance(p, dict) and _norm(p.get("name")) == _norm(project_name)),
        None,
    )
    project_created = target is None
    if target is None:
        apply_rule_to_project(
            work, project_name=project_name, rule_type="match_terms", rule_value=project_name.lower(), customer=customer_name
        )
        target = work["projects"][-1]
    elif _norm(_project_customer(target)) != _norm(customer_name):
        old = _project_customer(target)
        target["customer"] = customer_name
        if str(target.get("default_client", "")).strip() in ("", old):
            target["default_client"] = customer_name
    repo_terms: list[str] = []
    for slug_value in repos:
        repo_terms.extend([slug_value.split("/", 1)[1], slug_value])
    terms_now = _terms(target)
    merged = _merge(terms_now, repo_terms + terms)
    if merged != terms_now:  # untouched rules keep their own shape (a "a, b" string stays one)
        target["match_terms"] = merged
    try:
        normalize_profile(dict(target))
    except ValueError as exc:
        raise OnboardingError(str(exc)) from exc
    config_changed = work != payload or not config_existed

    # 2. Customer file: reuse the one this name already means, else a new one.
    # Its keys must hold the project's customer value exactly as saved (billing
    # matches keys exactly), which may differ in case from the name typed here.
    customers, _ = load_customers(data_dir)
    existing = _find_customer(customers, customer_name)
    folder = customers_dir(data_dir)
    if existing is not None:
        slug = existing.slug
        path = folder / f"{slug}.yaml"
        before = read_customer_text(path)
    else:
        slug = customer_slug(customer_name)
        taken = {c.slug for c in customers}
        base, n = slug, 2
        while slug in taken or (folder / f"{slug}.yaml").exists():
            slug = f"{base[:60]}-{n}"
            n += 1
        path = folder / f"{slug}.yaml"
        before = ""
    change = CustomerChange(
        display_name=customer_name if existing is None else None,
        billing_model="hourly" if existing is None else None,
        hourly_rate_eur=rate,
        add_keys=list(dict.fromkeys([customer_name, _project_customer(target)])),
    )
    try:
        after = apply_change(before, change)
        customer = parse_customer(slug, after)
    except CustomerFileError as exc:
        raise OnboardingError(f"{path.name}: {exc}") from exc
    customer_changed = after != before


    if not dry_run:
        # Customer first: a project that bills to a missing customer shows as "internal",
        # while a customer with no project yet is harmless. Running again finishes either.
        if customer_changed:
            write_customer(path, after)
        if config_changed:
            backup_projects_config_if_exists(config_path)
            save_projects_config_payload(config_path, work)

    return {
        "changed": customer_changed or config_changed,
        "dry_run": dry_run,
        "created": {
            "customer": existing is None,
            "project": project_created,
            "config": not config_existed,
        },
        "customer": {**customer.as_dict(), "file": _home_label(path)},
        "project": {
            "name": str(target.get("name", "")).strip(),
            "customer": _project_customer(target),
            "match_terms": _terms(target),
        },
        "config_path": str(config_path),
    }

