import unittest

from submission_policy import excluded, submission_branch


class PolicyTest(unittest.TestCase):
    def test_concurrent_and_legacy_submissions(self):
        for branch in ('upstream-submit', 'upstream-submit/20261227', 'upstream-submit-tests-20261027'):
            self.assertTrue(submission_branch(branch), branch)
        for branch in ('work', 'work-hugo-project', 'main', 'upstream-submitter',
                       'upstream-submit/', 'upstream-submit-', 'upstream-submit//pr'):
            self.assertFalse(submission_branch(branch), branch)

    def test_fork_tools_and_nested_assistant_files(self):
        for path in ('.github/workflows/fork-ci.yml', '.github/workflows/upstream-pr-monitor.yml',
                     '.github/workflows/fork-review.yaml', '.github/workflows/sync-upstream-main.yml',
                     'scripts/submission_policy.py', 'scripts/open_upstream_pr.sh',
                     'scripts/branch_lifecycle.py', 'scripts/test_branch_lifecycle.py',
                     'scripts/mirror_sync.py', 'scripts/test_mirror_sync.py',
                     'scripts/branch_cleanup.py', 'scripts/test_branch_cleanup.py',
                     '.github/copilot-instructions.md', '.specify/scripts/build.sh',
                     '.omp/commands/test.md', 'module/AGENTS.md', 'client/.cursor/rules/test.mdc'):
            self.assertTrue(excluded(path), path)

    def test_upstream_workflows_and_lookalike_names_survive(self):
        for path in ('.github/workflows/deploy-on-merge.yaml', '.github/workflows/ci.yml',
                     'docs/agents.md.example', 'src/agents/service.py', '.gitignore',
                     'scripts/sync_readme.py', 'scripts/open_upstream_pr.sh.example'):
            self.assertFalse(excluded(path), path)

    def test_project_scoped_ci(self):
        self.assertTrue(excluded('.github/workflows/maven.yml', 'leejongyoung/egovframe-mobile-device-api-legacy'))
        self.assertFalse(excluded('.github/workflows/maven.yml', 'leejongyoung/egovframe-eclipse-plugins'))
        self.assertTrue(excluded('Casks/app.rb', 'leejongyoung/homebrew-egovframe'))
        self.assertFalse(excluded('.github/workflows/ci.yml', 'leejongyoung/homebrew-egovframe'))
