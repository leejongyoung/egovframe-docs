import subprocess
import tempfile
from types import SimpleNamespace
import unittest

import mirror_sync


class MirrorSyncTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        for repo in ('runner', 'origin', 'upstream'):
            self.git('init', '--bare', '-q', repo, repo='.')
        for remote in ('origin', 'upstream'):
            self.git('remote', 'add', remote, f'{self.root}/{remote}')
        self.messages, self.warnings, self.posts = [], [], []
        self.ctx = SimpleNamespace(
            fork='owner/project', upstream='official/project', base='master', issue=57,
            publish=True, heads={}, refs={}, protected=set(), busy=set(), local_pulls=[],
            git=self.git, api=self.api, log=self.messages.append, warn=self.warnings.append,
            refresh_busy=self.refresh_busy,
        )

    def git(self, *args, repo='runner', data=None):
        return subprocess.check_output(
            ['git', '-C', f'{self.root}/{repo}', '-c', 'user.name=Test',
             '-c', 'user.email=test@example.org', *args],
            input=data, text=True, stderr=subprocess.PIPE).strip()

    def commit(self, text, parent=None, workflow=False):
        blob = self.git('hash-object', '-w', '--stdin', repo='upstream', data=text + '\n')
        tree = self.git('mktree', repo='upstream', data=f'100644 blob {blob}\tfile.yml\n')
        if workflow:
            for name in ('workflows', '.github'):
                tree = self.git('mktree', repo='upstream', data=f'040000 tree {tree}\t{name}\n')
        parents = ('-p', parent) if parent else ()
        return self.git('commit-tree', tree, *parents, '-m', text, repo='upstream')

    def seed(self, heads, refs):
        for name, tip in refs.items():
            self.git('update-ref', f'refs/heads/{name}', tip, repo='upstream')
        self.git('push', f'{self.root}/origin',
                 *(f'{tip}:refs/heads/{name}' for name, tip in heads.items()), repo='upstream')
        self.ctx.heads = heads.copy()
        self.ctx.refs = refs.copy()

    def fork_heads(self):
        lines = self.git('for-each-ref', '--format=%(refname:strip=2) %(objectname)',
                         'refs/heads', repo='origin')
        return dict(line.split() for line in lines.splitlines())

    def refresh_busy(self):
        for pull in self.ctx.local_pulls:
            self.ctx.busy.add(pull['base']['ref'])
            if pull['head']['repo']['full_name'] == self.ctx.fork:
                self.ctx.busy.add(pull['head']['ref'])

    def api(self, path, **payload):
        if '/compare/' in path:
            return {'status': 'diverged'}
        if path.endswith('/pulls/9'):
            return dict(self.ctx.local_pulls[-1], mergeable=False)
        self.assertEqual(f'repos/{self.ctx.fork}/pulls', path)
        self.posts.append(payload)
        head, base = payload['head'], payload['base']
        return {'number': 9, 'html_url': f'https://github.com/{self.ctx.fork}/pull/9',
                'head': {'ref': head, 'sha': self.ctx.heads[head], 'repo': {'full_name': self.ctx.fork}},
                'base': {'ref': base, 'sha': self.ctx.heads[base]}}

    def test_discover_only_official_numeric_tracks_and_preserve_local_history(self):
        old = self.commit('old')
        new = self.commit('new', old)
        local = self.commit('fork only', old)
        heads = {'master': old, 'work': old, '5.0.x': local, '5.1.x': old, '5.2.x': old, '5.3.x': old}
        names = ('main', 'hugo-project', 'v5.2.x', '4.x', '3.2.1', '４.１.x', '5.0.x', '5.1.x',
                 '5.2.x', '5.3.x', '10.23.x', 'legacy/5.1.x')
        self.seed(heads, {'master': old, **dict.fromkeys(names, new)})
        self.ctx.protected.add('5.1.x')
        self.ctx.busy.add('5.2.x')
        mirror_sync.run(self.ctx)
        self.assertEqual({**heads, '5.3.x': new, '10.23.x': new}, self.fork_heads())
        self.assertTrue(any('5.0.x' in warning and local in warning for warning in self.warnings))

    def test_lease_rejects_rewind_and_racing_creation_even_if_both_are_ancestors(self):
        root = self.commit('root')
        observed = self.commit('observed', root)
        tip = self.commit('tip', observed)
        heads = {'master': root, 'work': observed, '5.1.x': root}
        self.seed(heads, {'master': tip, '5.1.x': tip})
        self.ctx.heads = {'master': observed, 'work': observed}
        mirror_sync.run(self.ctx)
        self.assertEqual(heads, self.fork_heads())
        self.assertFalse(self.posts)
        for name in ('master', '5.1.x'):
            self.assertTrue(any(name in warning for warning in self.warnings))

    def test_new_contribution_during_fetch_pins_its_source(self):
        old = self.commit('root')
        tip = self.commit('update', old)
        heads = {'master': old, 'work': old}
        self.seed(heads, {'master': tip})
        self.ctx.local_pulls.append({'base': {'ref': 'release'},
                                     'head': {'ref': 'master', 'repo': {'full_name': self.ctx.fork}}})
        mirror_sync.run(self.ctx)
        self.assertEqual(heads, self.fork_heads())
        self.assertFalse(self.posts)

    def test_no_workflow_installation_even_via_new_ref(self):
        root = self.commit('root')
        tip = self.commit('workflow', root, workflow=True)
        heads = {'master': root, 'work': root}
        self.seed(heads, {'master': tip, '5.1.x': tip})
        mirror_sync.run(self.ctx)
        self.assertEqual(heads, self.fork_heads())
        self.assertFalse(self.posts)

    def test_conflicting_docs_pr_is_review_only_and_pins_the_existing_mirror(self):
        root = self.commit('base')
        head = self.commit('official', root)
        work = self.commit('custom', root)
        heads = {'master': root, 'work': root, 'hugo-project': head, 'work-hugo-project': work}
        self.seed(heads, {'master': root, 'hugo-project': head})
        self.ctx.fork = 'owner/egovframe-docs'
        self.ctx.local_pulls.append({'head': {'repo': {'full_name': 'other/docs'}, 'ref': 'hugo-project'},
                                     'base': {'ref': 'work-hugo-project'}})
        self.ctx.publish = False
        mirror_sync.run(self.ctx)
        self.assertFalse(self.posts)
        self.ctx.publish = True
        mirror_sync.run(self.ctx)
        post, = self.posts
        self.assertEqual(('hugo-project', 'work-hugo-project'), (post['head'], post['base']))
        self.assertIn('Refs: #57', post['body'])
        self.assertIn('충돌', post['body'])
        self.assertNotIn('closes', post['body'].lower())
        self.ctx.refs['hugo-project'] = self.commit('later', head)
        self.warnings.clear()
        mirror_sync.run(self.ctx)
        self.assertEqual([post], self.posts)
        self.assertEqual(heads, self.fork_heads())
        self.assertTrue(any('충돌' in warning and '/pull/9' in warning for warning in self.warnings))


if __name__ == '__main__':
    unittest.main()
