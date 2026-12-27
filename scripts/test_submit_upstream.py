import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import submit_upstream as submit
from submit_upstream import git


FORK = 'owner/egovframe-docs'
UPSTREAM = 'eGovFramework/egovframe-docs'


class SubmissionRulesTest(unittest.TestCase):
    def test_only_explicit_publication_and_known_tracks(self):
        options = ['--pr', '1', '--title', 'Reviewed']
        for source, base in [('work', 'main'), ('work', 'master'), ('work-hugo-project', 'hugo-project')]:
            args = submit.arguments([FORK, UPSTREAM, source, base, *options])
            self.assertFalse(args.publish)
        for args in ([FORK, UPSTREAM, 'work', 'main', *options, '--publish'],
                     [FORK, UPSTREAM, 'work', 'main', *options, '--issue', '3', '--pub'],
                     [FORK, UPSTREAM, 'work', 'main', *options, '--pr', '1~2'],
                     [FORK, UPSTREAM, 'work', 'main', *options, '--head', 'work'],
                     [FORK, UPSTREAM, 'work', 'hugo-project', *options],
                     [FORK, 'up/other', 'work-hugo-project', 'hugo-project', *options],
                     ['--option/foo', UPSTREAM, 'work', 'main', *options]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                submit.arguments(args)

    def test_occupied_ref_namespaces(self):
        self.assertEqual('upstream-submit', submit.branch_name(['upstream-submit-old']))
        self.assertRegex(submit.branch_name(['upstream-submit']), r'^upstream-submit-[^/]+$')
        self.assertRegex(submit.branch_name(['upstream-submit/theme']), r'^upstream-submit/[^/]+$')

    def test_real_issue_must_precede_and_link_each_pr(self):
        issue = dict(number=7, html_url=f'https://github.com/{FORK}/issues/7', created_at='2025-01-01')
        pr = dict(number=8, body='Closes #7', created_at='2025-01-02')
        batch = [pr, dict(pr, number=9, body=issue['html_url'])]
        submit.check_issues(FORK, batch, [issue])
        for bad in [dict(issue, pull_request={}), dict(issue, created_at='2025-01-03')]:
            with self.assertRaises(ValueError):
                submit.check_issues(FORK, batch, [bad])
        for body in ['Closes #70', 'unrelated/repo#7', 'https://github.com/other/repo/issues/7']:
            with self.assertRaises(ValueError):
                submit.check_issues(FORK, [pr, dict(pr, number=9, body=body)], [issue])


class SubmissionGitTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        env = patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                         GIT_AUTHOR_NAME='Tester', GIT_AUTHOR_EMAIL='test@example.org',
                         GIT_COMMITTER_NAME='Tester', GIT_COMMITTER_EMAIL='test@example.org')
        env.start()
        self.addCleanup(env.stop)
        for key in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY'):
            os.environ.pop(key, None)
        git('init', '-q', '-b', 'work')

    def tree(self, files):
        entries = []
        for path, data in files.items():
            blob = git('hash-object', '-w', '--stdin', data=data).strip()
            entries.append(b'100644 ' + blob + b'\t' + path.encode() + b'\0')
        git('read-tree', '--empty', index='fixture.index')
        git('update-index', '-z', '--index-info', data=b''.join(entries), index='fixture.index')
        return git('write-tree', index='fixture.index').decode().strip()

    def record(self, files, *parents):
        args = [arg for sha in parents for arg in ('-p', sha)]
        return git('commit-tree', self.tree(files), *args, data=b'fixture\n').decode().strip()

    def merge(self, parent, files):
        head = self.record(files, parent)
        return dict(number=1, merge_commit_sha=self.record(files, parent, head), head={'sha': head})

    def test_selected_delta_preserves_upstream_and_local_work(self):
        name = '한글 [1].txt'
        common = b'one\ntwo\nthree\nfour\nfive\nsix\nseven\n'
        initial = {name: common, 'remove': b'old', 'overlap/file': b'original'}
        root = self.record(initial)
        base = self.record({**initial, name: common + b'upstream\n', 'new': b'upstream',
                            'AGENTS.md': b'upstream', 'overlap/file': b'newer'}, root)
        work = {**initial, name: common + b'unreviewed\n', 'unrelated': b'no'}
        parent = self.record(work, root)
        selected = {**work, name: work[name].replace(b'one', b'edited'), 'asset': b'\0\x01',
                    'AGENTS.md': b'private', '.github/workflows/upstream-pr-monitor.yml': b'no',
                    'overlap/file': b'different', '.omp/note': b'no'}
        del selected['remove']
        pr = self.merge(parent, selected)
        tip = self.record({**selected, 'later': b'also unreviewed'}, pr['merge_commit_sha'])
        git('update-ref', 'refs/heads/work', tip)
        stage = self.tree({'staged': b'local'})
        git('read-tree', stage)
        Path('staged').write_bytes(b'local edit')
        tree = submit.prepare(FORK, base, tip, [pr], {'overlap'})
        self.assertEqual(self.tree({name: common.replace(b'one', b'edited') + b'upstream\n',
                                    'new': b'upstream', 'AGENTS.md': b'upstream',
                                    'overlap/file': b'newer', 'asset': b'\0\x01'}), tree)
        self.assertEqual(stage, git('write-tree').decode().strip())
        self.assertEqual(tip, git('rev-parse', 'HEAD').decode().strip())
        self.assertEqual(b'local edit', Path('staged').read_bytes())

    def test_squash_and_merge_in_integration_order_not_input_order(self):
        root = self.record({})
        first = self.record({'a': b'first'}, root)
        files = {'a': b'first', 'b': b'second'}
        head = self.record(files, first)
        squash = self.record(files, root)
        pr = dict(number=2, head={'sha': head}, merge_commit_sha=squash, commits=2)
        final = {'a': b'updated', 'b': b'second'}
        other = self.merge(squash, final)
        tree = submit.prepare(FORK, root, other['merge_commit_sha'], [other, pr], set())
        self.assertEqual(self.tree(final), tree)
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            submit.merge_parent(dict(pr, merge_commit_sha=head))
        with self.assertRaisesRegex(ValueError, 'first-parent'):
            submit.ordered_prs(self.record(files, root, squash), [pr])

    def test_conflict_fork_only_and_empty_submissions_fail(self):
        root = self.record({'a': b'original\n'})
        pr = self.merge(root, {'a': b'reviewed\n'})
        with self.assertRaises(subprocess.CalledProcessError):
            submit.prepare(FORK, self.record({'a': b'upstream\n'}, root), pr['merge_commit_sha'], [pr], set())
        private = self.merge(root, {'a': b'original\n', '.specify/tool': b'private'})
        with self.assertRaisesRegex(ValueError, 'no eligible'):
            submit.prepare(FORK, root, private['merge_commit_sha'], [private], set())
        revert = self.merge(pr['merge_commit_sha'], {'a': b'original\n'})
        with self.assertRaisesRegex(ValueError, 'empty'):
            submit.prepare(FORK, root, revert['merge_commit_sha'], [pr, revert], set())

    def test_cross_policy_rename_cannot_turn_into_a_deletion_or_addition(self):
        for old, new in [('AGENTS.md', 'README.md'), ('public', '.omp/note')]:
            root = self.record({old: b'unchanged text'})
            pr = self.merge(root, {new: b'unchanged text'})
            with self.assertRaisesRegex(ValueError, 'rename'):
                submit.prepare(FORK, root, pr['merge_commit_sha'], [pr], set())

    def test_homebrew_mixed_file_sections_cannot_leak(self):
        root = self.record({})
        for marker in (b'<!-- work-only:start -->', b'# work-only:end'):
            pr = self.merge(root, {'README.md': b'public\n' + marker + b'\nprivate\n'})
            with self.assertRaisesRegex(ValueError, 'work-only'):
                submit.prepare('owner/homebrew-egovframe', root, pr['merge_commit_sha'], [pr], set())

    def test_origin_push_override_is_not_trusted(self):
        git('remote', 'add', 'origin', f'git@github.com:{FORK}.git')
        submit.check_origin(FORK)
        git('remote', 'set-url', '--push', 'origin', f'https://github.com/{UPSTREAM}.git')
        with self.assertRaisesRegex(ValueError, 'origin'):
            submit.check_origin(FORK)

    def test_racing_head_cannot_be_fast_forwarded(self):
        root = self.record({})
        next_commit = self.record({'a': b'reviewed'}, root)
        git('init', '-q', '--bare', 'remote.git')
        git('remote', 'add', 'origin', str(Path('remote.git').resolve()))
        name = submit.branch_name(submit.remote_heads('origin', 'upstream-submit*'))
        submit.push(root, name)
        with self.assertRaises(subprocess.CalledProcessError):
            submit.push(next_commit, name)
        self.assertEqual(root, submit.fetch('origin', name))
