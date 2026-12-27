import os
import subprocess
import tempfile
import unittest
from itertools import count
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from branch_cleanup import run


class CleanupTest(unittest.TestCase):
    def git(self, *args):
        return subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.org',
                               *args], cwd=self.root, env=self.env, input='', text=True,
                              capture_output=True, check=True).stdout.strip()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        self.env = {'HOME': self.root, 'PATH': os.environ['PATH'], 'GIT_CONFIG_NOSYSTEM': '1'}
        self.git('init', '--bare', '-b', 'main')
        self.recovery = {'origin': {}, 'upstream': {}}
        for remote in self.recovery:
            self.git('init', '--bare', '-b', 'main', remote + '.git')
            self.git('remote', 'add', remote, remote + '.git')
        tree = self.git('mktree')
        self.tip = self.git('commit-tree', tree, '-m', 'topic')
        self.merge = self.git('commit-tree', tree, '-m', 'squash')
        work = self.git('commit-tree', tree, '-p', self.merge, '-m', 'later')
        self.hugo = self.git('commit-tree', tree, '-m', 'separate track')
        self.numbers = count(1)
        self.pulls, self.log, self.warnings = {}, [], []
        self.new_busy = set()
        self.ctx = SimpleNamespace(fork='me/docs', upstream='official/docs', publish=True,
                                   heads={'work': work, 'work-hugo-project': self.hugo}, refs={},
                                   busy=set(), protected=set(), git=self.git, api=self.api,
                                   log=self.log.append, warn=self.warnings.append,
                                   refresh_busy=lambda: self.ctx.busy.update(self.new_busy))

    def api(self, path):
        url = urlsplit(path)
        query = parse_qs(url.query)
        return self.pulls.get((url.path, query['state'][0], query['head'][0]), [])

    def pull(self, name, *, submission=False, merged=True, base='work'):
        repo = self.ctx.upstream if submission else self.ctx.fork
        number = next(self.numbers)
        sha = self.ctx.heads.setdefault(name, self.tip)
        pr = dict(number=number, state='closed', merged_at='2026-01-01T00:00:00Z' if merged else None,
                  merge_commit_sha=self.merge, head=dict(ref=name, sha=sha, repo=dict(full_name='ME/docs')),
                  base=dict(ref=base, repo=dict(full_name=repo)))
        key = (f'repos/{repo}/pulls', 'closed', f'me:{name}')
        self.pulls.setdefault(key, []).insert(0, pr)
        remote = 'upstream' if submission else 'origin'
        self.recovery[remote][f'refs/pull/{number}/head'] = sha
        return pr

    def seed(self):
        for remote, recovery in self.recovery.items():
            refs = recovery.copy()
            if remote == 'origin':
                refs.update({f'refs/heads/{name}': sha for name, sha in self.ctx.heads.items()})
            if refs:
                self.git('push', remote, *(f'{sha}:{ref}' for ref, sha in refs.items()))

    def branches(self):
        lines = self.git('ls-remote', '--heads', 'origin').splitlines()
        return {ref.removeprefix('refs/heads/'): sha for sha, ref in (line.split('\t') for line in lines)}

    def test_dry_run_then_retire_squash_hugo_and_ended_submissions(self):
        keep = self.ctx.heads.copy()
        self.pull('fix/syntax&docs')
        self.pull('docs/theme', base='work-hugo-project')['merge_commit_sha'] = self.hugo
        self.pull('upstream-submit', submission=True, base='main', merged=False)
        self.pull('upstream-submit-alt', submission=True, base='main')
        self.seed()
        before = self.branches()
        self.ctx.publish = False
        run(self.ctx)
        self.assertEqual(before, self.branches())
        self.assertTrue(any('upstream-submit' in line and 'refs/pull/' in line for line in self.log))
        self.ctx.publish = True
        run(self.ctx)
        self.assertEqual(keep, self.branches())

    def test_preserve_reserved_unknown_shared_protected_and_open_branches(self):
        for name in ('main', 'master', 'work', 'work-hugo-project', 'hugo-project', 'develop', 'gh-pages',
                     '5.1.x', 'legacy/fix/old', 'unclassified/topic', 'fix/busy', 'ci/protected',
                     'feature/shared', 'infra/reopened'):
            self.pull(name)
        self.pull('upstream-submit/live', submission=True)
        self.ctx.protected.add('ci/protected')
        self.ctx.refs['feature/shared'] = self.hugo
        self.ctx.busy.update(('fix/busy', 'upstream-submit/live'))
        self.new_busy.add('infra/reopened')
        self.seed()
        run(self.ctx)
        self.assertEqual(self.ctx.heads, self.branches())

    def test_require_original_pr_exact_head_and_merge_on_correct_track(self):
        self.pull('fix/closed', merged=False)
        self.pull('docs/wrong-track', base='work-hugo-project')
        self.pull('fix/not-work', base='main')
        self.pull('feat/other-fork')['head']['repo'] = {'full_name': 'me/other'}
        self.pull('ci/deleted-fork')['head']['repo'] = None
        self.pull('fix/other-target')['base']['repo'] = {'full_name': 'other/docs'}
        self.pull('fix/changed')['head']['sha'] = self.merge
        self.pull('fix/reused')
        self.pull('fix/reused', merged=False)
        self.ctx.heads['fix/unmatched'] = self.tip
        self.pull('upstream-submit/other', submission=True)['head']['repo'] = {'full_name': 'other/docs'}
        self.pull('upstream-submit/changed', submission=True)['head']['sha'] = self.merge
        self.pull('upstream-submit/open', submission=True)['state'] = 'open'
        self.pull('upstream-submit/local')
        self.seed()
        run(self.ctx)
        self.assertEqual(self.ctx.heads, self.branches())

    def test_pr_ref_must_recover_exact_commit_from_correct_remote(self):
        self.pull('fix/missing')
        self.pull('upstream-submit-a', submission=True, merged=False)
        self.pull('upstream-submit-b', submission=True)
        self.recovery['upstream'].update(self.recovery['origin'])
        self.recovery['origin'].clear()
        del self.recovery['upstream']['refs/pull/2/head']
        self.recovery['upstream']['refs/pull/3/head'] = self.merge
        self.seed()
        run(self.ctx)
        self.assertEqual(self.ctx.heads, self.branches())

    def test_concurrent_push_rejects_entire_delete_batch(self):
        self.pull('fix/changed')
        self.pull('upstream-submit', submission=True)
        self.seed()
        self.git('--git-dir=origin.git', 'update-ref', 'refs/heads/fix/changed', self.merge)
        before = self.branches()
        with self.assertRaises(subprocess.CalledProcessError):
            run(self.ctx)
        self.assertEqual(before, self.branches())
