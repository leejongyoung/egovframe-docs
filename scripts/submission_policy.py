"""Paths and PR heads shared by the submitter and read-only upstream audit."""

import re


# Do not block all scripts, dotfiles or .github: upstream CI changes are valid PRs.
TOOLS = frozenset({
    '.omp', '.specify', '.agents', '.claude', '.codex', '.cursor', '.gemini',
    '.copilot', '.opencode', '.windsurf', '.cursorrules', '.windsurfrules', '.agent',
    'agents.md', 'claude.md', 'gemini.md', 'copilot-instructions.md',
})
FORK_PATHS = frozenset({
    '.github/agents', '.github/prompts', '.github/instructions', '.github/skills',
    '.github/FORK_PREVIEW.md',
    'scripts/open_upstream_pr.sh', 'scripts/open_upstream_pr.py',
    'scripts/submit_upstream.py', 'scripts/test_submit_upstream.py',
    'scripts/submission_policy.py', 'scripts/test_submission_policy.py',
    'scripts/monitor_upstream_prs.py', 'scripts/test_monitor_upstream_prs.py',
    'scripts/fork_github.py', 'scripts/close_resolved_issues.py',
    'scripts/branch_lifecycle.py', 'scripts/test_branch_lifecycle.py',
    'scripts/mirror_sync.py', 'scripts/test_mirror_sync.py',
    'scripts/branch_cleanup.py', 'scripts/test_branch_cleanup.py',
    'scripts/tests/test_close_resolved_issues.py', 'scripts/check_source_encoding.py',
    'scripts/prepare_fork_site.py', 'scripts/preview_fork.sh',
})
PROJECT_PATHS = {
    'egovframe-ex-cloud-data-stream': {'.github/workflows/iot-publisher-tests.yml'},
    'egovframe-mobile-device-api-legacy': {'.github/workflows/maven.yml'},
    'homebrew-egovframe': {
        '.github/MAINTENANCE.md', '.github/UPSTREAM_PR.md', '.github/style-exempt.txt',
        '.github/workflows/sync-upstream.yml', '.github/workflows/release.yml',
        '.github/workflows/sync-readme.yml', '.github/workflows/update-casks.yml',
        'Casks', 'scripts/check_tap.sh', 'scripts/pr_summary.py', 'scripts/update_casks.py',
        'scripts/publish_releases.py', 'scripts/release_notes.py', 'scripts/preview_tap.sh',
        'tests/fixtures/Casks', 'tests/test_open_upstream_pr.py', 'tests/test_pr_summary.py',
        'tests/test_publish_releases.py', 'tests/test_release_notes.py', 'tests/test_update_casks.py',
    },
}


def submission_branch(name: str) -> bool:
    # A Git ref cannot be both a branch and the parent directory of another ref.
    return re.fullmatch(r'upstream-submit(?:[/-][^/\s]+(?:/[^/\s]+)*)?', name) is not None


def excluded(path: str, fork: str = '') -> bool:
    if re.fullmatch(r'\.github/workflows/(?:fork-[^/]+|upstream-pr-monitor|'
                    r'check-upstream-pr-hygiene|close-resolved-issues|sync-upstream[^/]*)\.ya?ml', path):
        return True
    parts = path.split('/')
    if any(part.casefold() in TOOLS for part in parts):
        return True
    project = PROJECT_PATHS.get(fork.rsplit('/', 1)[-1], ())
    for i in range(1, len(parts) + 1):
        prefix = '/'.join(parts[:i])
        if prefix in FORK_PATHS or prefix in project:
            return True
    return False
