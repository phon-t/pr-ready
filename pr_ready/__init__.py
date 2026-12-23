"""pr-ready-checker: a pre-PR gate. Run the gate with run_gate(); render with GateReport.render_text()/to_json()."""

from __future__ import annotations

from pathlib import Path

from . import checks, fixers, git_range, runners
from .git_range import GitError, collect_repo, pr_diff, diff_check, changed_paths
from .report import CheckResult, GateReport, Severity, build_pr_body

__all__ = ["run_gate", "GateReport", "CheckResult", "Severity", "build_pr_body"]


_TEMPLATE_MAX_BYTES = 64 * 1024


def _read_pr_template(root: Path) -> str | None:
    """Read the repo PR template, or None if there is no usable one.

    The template path is repo-chosen, so it must resolve inside the
    repository (same containment check as the whitespace fixer): a
    symlinked template pointing outside the repo is treated as no
    template, rather than leaking an arbitrary readable file into the
    model context or a public PR body. Oversized templates are also
    treated as no template.
    """
    template_path = root / ".github" / "PULL_REQUEST_TEMPLATE.md"
    try:
        resolved = template_path.resolve()
        if not resolved.is_relative_to(root.resolve()):
            return None
        if not resolved.is_file() or resolved.stat().st_size > _TEMPLATE_MAX_BYTES:
            return None
        return resolved.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def run_gate(
    cwd: str | Path = ".",
    strict: bool = False,
    fix: bool = False,
    full: bool = False,
    issue: str = "",
    *,
    via_tool: bool = False,
) -> GateReport:
    """Run all pre-PR checks and return a GateReport.

    Check order: branch, clean-tree, whitespace, large-files, secrets,
    debug, lint, tests, commits, pr-body, docs-drift, ci. If ``fix`` is
    true, ruff auto-fixes and trailing-whitespace fixes are applied
    before the lint check runs.

    When ``via_tool`` is true (the model called ``pr_ready_check``),
    repo-chosen code runs only for repos on the owner's trusted list
    (see :mod:`pr_ready.trust`), and with a minimal environment. The
    CLI, slash command and hook call with the default ``False``.
    """
    try:
        info = collect_repo(cwd)
    except GitError as exc:
        return GateReport(
            results=[
                CheckResult(
                    id="repo",
                    title="Git repository",
                    severity=Severity.FAIL,
                    detail=str(exc),
                    fix="run inside a git repository, on a branch with commits",
                )
            ],
            repo=str(cwd),
            branch="",
            base="",
            strict=strict,
        )

    results: list[CheckResult] = []

    if fix:
        applied, detail = fixers.apply_ruff_fixes(info.root, via_tool=via_tool)
        results.append(
            CheckResult(
                id="autofix",
                title="Auto-fix (ruff)",
                severity=Severity.PASS if applied else Severity.SKIP,
                detail=detail,
                fix="" if applied else "ruff check --fix .",
            )
        )
        ws_applied, ws_detail = fixers.apply_whitespace_fixes(info.root, info.merge_base)
        results.append(
            CheckResult(
                id="autofix-whitespace",
                title="Auto-fix (whitespace)",
                severity=Severity.PASS if ws_applied else Severity.SKIP,
                detail=ws_detail,
                fix="" if ws_applied else "strip trailing whitespace on flagged lines",
            )
        )

    files, added = pr_diff(info.root, info.merge_base)
    changed = changed_paths(info.root, info.merge_base)
    ws_problems = diff_check(info.root, info.merge_base)

    _, changed_list, _untracked = git_range.status_porcelain(info.root)

    results.append(checks.check_branch(info))
    results.append(checks.check_clean_tree(info, changed_list))
    results.append(checks.check_whitespace(ws_problems))
    results.append(
        checks.check_large_files(files, git_range.blob_sizes(info.root, [c.path for c in files]))
    )
    results.append(checks.check_secrets(added))
    results.append(checks.check_debug(added, strict=strict))
    results.append(runners.check_lint(info.root, via_tool=via_tool))
    results.append(runners.check_tests(info.root, changed, full=full, via_tool=via_tool))
    results.append(checks.check_commits(info))

    issue_ref = issue or checks.infer_issue_ref(info)
    template_text = _read_pr_template(info.root)
    results.append(checks.check_pr_body(issue_ref, template_text is not None))
    results.append(checks.check_docs_drift(changed))
    results.append(runners.check_ci(info.root))

    return GateReport(
        results=results,
        repo=str(info.root),
        branch=info.branch,
        base=info.base_ref,
        strict=strict,
    )


def draft_pr_body(
    cwd: str | Path = ".",
    strict: bool = False,
    full: bool = False,
    issue: str = "",
    report: GateReport | None = None,
) -> str:
    """Run the gate and render a Markdown PR body from the report.

    When *report* is given, the draft is built from that report instead
    of running the gate a second time (the tool handler already ran it).
    """
    try:
        info = collect_repo(cwd)
    except GitError as exc:
        return f"Could not collect repo: {exc}"

    issue_ref = issue or checks.infer_issue_ref(info)
    template_text = _read_pr_template(info.root)
    if report is None:
        report = run_gate(cwd, strict=strict, full=full, issue=issue)
    # info.commits is newest-first (git log order); the draft reads
    # better oldest-first.
    subjects = [c.subject for c in reversed(info.commits)]
    return build_pr_body(template_text, report, issue_ref, subjects)
