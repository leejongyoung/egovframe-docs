from contextlib import redirect_stdout
from io import StringIO
import subprocess
import unittest

from unittest.mock import patch

from monitor_upstream_prs import (API, END, FORK, OWNER, START, URL, action_results, actions,
                                  audit, main, publish, report, split_report, updated_body)


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self.pr = dict(number=12, user={'login': OWNER}, base={'ref': 'main'}, draft=False,
                       head={'sha': 'abcdef123', 'repo': {'id': 2, 'full_name': FORK},
                             'ref': 'upstream-submit/123'},
                       title='제목 | `표`\n<!-- upstream-pr-monitor:end -->')
        self.run_info = dict(id=3, head_sha='abcdef123', head_repository={'id': 2},
                             head_branch='upstream-submit/123', event='pull_request_target',
                             path='.github/workflows/merge.yaml', workflow_id=7,
                             pull_requests=[], conclusion='startup_failure')

    def test_startup_failure_without_checks_or_pr_list(self):
        result = actions(self.pr, [self.run_info])
        self.assertIn('startup_failure', result)
        self.assertIn('/actions/runs/3', result)

    def test_stale_or_unrelated_runs_do_not_count(self):
        changes = [dict(head_sha='old'), dict(head_repository={'id': 3}), dict(head_branch='other'),
                   dict(event='push'), dict(pull_requests=[{'number': 15}])]
        self.assertEqual('기록 없음', actions(self.pr, [dict(self.run_info, **c) for c in changes]))

    def test_newest_per_workflow_independent_of_order(self):
        runs = [dict(self.run_info, id=6, conclusion=None, status='in_progress'), self.run_info,
                dict(self.run_info, id=1, workflow_id=9, conclusion='success')]
        result = actions(self.pr, runs)
        self.assertNotIn('startup_failure', result)
        self.assertIn('success', result)
        self.assertIn('in_progress', result)

    def test_only_own_prs_require_submission_branch_and_fork(self):
        other = dict(self.pr, number=14, user={'login': 'contributor'}, head={'ref': 'work'})
        for branch, repo, valid in [
                ('upstream-submit', FORK.upper(), True), ('upstream-submit-123', FORK, True),
                ('upstream-submit/123', FORK, True), ('upstream-submit123', FORK, False),
                ('work', FORK, False), ('fix/topic', FORK, False),
                ('upstream-submit/123', 'other/repo', False), ('upstream-submit', None, False)]:
            head = dict(self.pr['head'], ref=branch, repo={'full_name': repo} if repo else None)
            pr = dict(self.pr, head=head, user={'login': OWNER.upper()})
            with self.subTest(branch=branch, repo=repo), \
                    patch('monitor_upstream_prs.pages', return_value=[[{'filename': 'doc.md'}]]) as files, \
                    patch('monitor_upstream_prs.gh_json', return_value=dict(pr, changed_files=1)):
                problems, _ = audit([pr, other])
                self.assertEqual([] if valid else [12], list(problems))
                files.assert_called_once_with(f'{API}/pulls/12/files?per_page=100')

    def test_legacy_head_requires_exact_pr_fork_branch_and_revision(self):
        sha = 'a' * 40
        head = dict(self.pr['head'], ref='fix/topic', sha=sha)
        accepted = [[f'{URL}/pull/12', 'fix/topic', sha]]
        for number, change in [(13, {}), (12, {'ref': 'fix/other'}), (12, {'sha': 'b' * 40}),
                               (12, {'repo': {'full_name': 'other/fork'}})]:
            pr = dict(self.pr, number=number, head=dict(head, **change))
            with self.subTest(number=number, change=change), \
                    patch('monitor_upstream_prs.pages', return_value=[[dict(filename='doc.md')]]), \
                    patch('monitor_upstream_prs.gh_json', return_value=dict(pr, changed_files=1)):
                problems, exceptions = audit([pr], accepted)
                self.assertIn('upstream-submit', ' '.join(problems[number]))
                self.assertFalse(exceptions)

    def test_legacy_head_is_visible_and_does_not_exempt_renames(self):
        sha = 'a' * 40
        pr = dict(self.pr, head=dict(self.pr['head'], ref='fix/topic', sha=sha))
        args = ['monitor', '--publish', '--legacy-head', f'{URL}/pull/12', 'fix/topic', sha]
        for previous in [None, 'AGENTS.md']:
            change = dict(filename='doc.md')
            if previous:
                change.update(status='renamed', previous_filename=previous)
            with self.subTest(previous=previous), patch('sys.argv', args), redirect_stdout(StringIO()), \
                    patch('monitor_upstream_prs.pages', side_effect=[[[pr]], [[change]]]), \
                    patch('monitor_upstream_prs.gh_json', side_effect=[dict(pr, changed_files=1), []]), \
                    patch('monitor_upstream_prs.action_results', return_value={12: '기록 없음'}), \
                    patch('monitor_upstream_prs.work_issues', return_value=[]), \
                    patch('monitor_upstream_prs.publish') as board:
                if previous:
                    with self.assertRaises(SystemExit) as error:
                        main()
                    self.assertEqual(1, error.exception.code)
                    self.assertIn('AGENTS.md', board.call_args.args[0])
                else:
                    main()
                    self.assertNotIn('제출 정책 위반', board.call_args.args[0])
                self.assertIn('기존 제출 브랜치명 예외 1건', board.call_args.args[0])
                self.assertIn('fix/topic', board.call_args.args[0])

    def test_renamed_and_new_forbidden_paths_reach_board_and_log_before_failure(self):
        path = '.omp/`|\\n\n::error::##[error]' + END
        changes = [[dict(filename='doc.md', previous_filename='AGENTS.md', status='renamed')],
                   [dict(filename=path), dict(filename='.github/workflows/check-upstream-pr-hygiene.yml')]]
        log = StringIO()
        with patch('sys.argv', ['monitor', '--publish']), redirect_stdout(log), \
                patch('monitor_upstream_prs.pages', side_effect=[[[self.pr]], changes]), \
                patch('monitor_upstream_prs.gh_json', side_effect=[dict(self.pr, changed_files=3), []]), \
                patch('monitor_upstream_prs.action_results', return_value={12: '기록 없음'}), \
                patch('monitor_upstream_prs.work_issues', return_value=[]), \
                patch('monitor_upstream_prs.publish') as publish_board, self.assertRaises(SystemExit) as error:
            main()
        self.assertEqual(1, error.exception.code)
        for text in [publish_board.call_args.args[0], log.getvalue()]:
            self.assertIn('AGENTS.md', text)
            self.assertIn('check-upstream-pr-hygiene.yml', text)
            self.assertIn('.omp/', text)
            self.assertNotIn('::error::', text)
            self.assertNotIn('##[', text)
            self.assertNotIn(END, text)
        self.assertEqual(3, len(log.getvalue().splitlines()))

    def test_incomplete_or_changing_diff_cannot_pass(self):
        for count, sha in [(3001, 'abcdef123'), (2, 'abcdef123'), (1, 'new')]:
            detail = dict(changed_files=count, head={'sha': sha})
            with self.subTest(detail=detail), \
                    patch('monitor_upstream_prs.pages', return_value=[[dict(filename='doc.md')]]), \
                    patch('monitor_upstream_prs.gh_json', return_value=detail):
                problems, _ = audit([self.pr])
                self.assertIn(12, problems)
        with patch('monitor_upstream_prs.pages', side_effect=subprocess.CalledProcessError(1, 'gh')):
            problems, _ = audit([self.pr])
            self.assertIn(12, problems)

    def test_monitor_only_skips_audit_but_still_publishes(self):
        pr = dict(self.pr, head=dict(self.pr['head'], ref='work'))
        with patch('sys.argv', ['monitor', '--publish', '--monitor-only']), \
                patch('monitor_upstream_prs.pages', side_effect=[[[pr]]]), \
                patch('monitor_upstream_prs.gh_json', side_effect=[[]]), \
                patch('monitor_upstream_prs.action_results', return_value={12: '기록 없음'}), \
                patch('monitor_upstream_prs.work_issues', return_value=[]), \
                patch('monitor_upstream_prs.publish') as publish_board:
            main()
        self.assertIn('/pull/12', publish_board.call_args.args[0])

    def test_many_forbidden_paths_do_not_overflow_a_single_row(self):
        paths = [dict(filename=f'.omp/{i}' + '나' * 500) for i in range(100)]
        with patch('monitor_upstream_prs.pages', return_value=[paths]), \
                patch('monitor_upstream_prs.gh_json', return_value=dict(self.pr, changed_files=100)):
            problems, _ = audit([self.pr])
        summary = report([self.pr], [], [], {12: '기록 없음'}, problems)
        self.assertIn('총 100건', summary)
        self.assertLess(len(summary.encode()), 52000)

    def test_manual_notes_survive_repeat_refresh_and_title_cannot_end_section(self):
        issue = {'state': 'open', 'body': f'수동 메모\n{START}\n{END}\n추적'}
        refs = [{'number': 7, 'body': f'{URL}/pull/12 {URL}/pull/12'},
                {'number': 5, 'body': f'{URL}/pull/120'}]
        summary = report([self.pr], [], refs, {12: '기록 없음'})
        self.assertNotIn('<!--', summary)
        self.assertEqual(1, summary.count('#7'))
        self.assertNotIn('#5', summary)
        body = updated_body(issue, summary)
        self.assertTrue(body.startswith('수동 메모\n'))
        self.assertTrue(body.endswith('\n추적'))
        self.assertEqual(body, updated_body(dict(issue, body=body), summary))

    def test_empty_open_list_distinguishes_closed_and_merged(self):
        closed = dict(number=7, title='종료', merged_at=None, closed_at='2026-12-22')
        merged = dict(closed, number=8, title='완료', merged_at='2026-12-22')
        summary = report([], [closed, merged], [], {})
        self.assertIn('열린 PR 0건', summary)
        self.assertIn('미병합 종료 · [7]', summary)
        self.assertIn('병합 · [8]', summary)

    def test_large_queue_indexes_runs_on_following_pages(self):
        opened = [self.pr] + [dict(self.pr, number=i, head=dict(self.pr['head'], sha=str(i)))
                              for i in range(100, 200)]
        with patch('monitor_upstream_prs.gh_json', side_effect=[
                {'total_count': 101, 'workflow_runs': []}, {'workflow_runs': [self.run_info]}]):
            results = action_results(opened)
        self.assertIn('startup_failure', results[12])
        self.assertEqual('기록 없음', results[120])

    def test_overflow_pages_preserve_rows_manual_comments_and_repeat_updates(self):
        opened = [dict(self.pr, number=i, title='제목' * 90) for i in range(1, 161)]
        summary = report(opened, [], [], {pr['number']: '기록 없음' for pr in opened})
        first, rest = split_report(summary)
        self.assertTrue(rest)
        for part in [first, *rest]:
            self.assertLess(len(part.encode()), 65536)
        self.assertEqual(160, (first + ''.join(rest)).count('/pull/'))
        issue = {'body': f'메모\n{START}\n{END}', 'state': 'open'}
        comments = [{'body': '<!-- upstream-pr-monitor:page:2 -->\n직접 기록', 'user': {'login': OWNER}}]

        def save(path, method, body):
            if method == 'POST':
                comment = dict(id=len(comments), html_url='url', user={'login': 'github-actions[bot]'}, body=body)
                comments.append(comment)
                return comment
            if '/comments/' in path:
                comments[int(path.split('/')[-1])]['body'] = body
            else:
                issue['body'] = body

        with patch('monitor_upstream_prs.gh_json', return_value=issue), \
                patch('monitor_upstream_prs.pages', return_value=[comments]), \
                patch('monitor_upstream_prs.write_body', side_effect=save) as write:
            publish(summary)
            self.assertIn('[2쪽]', issue['body'])
            write.reset_mock()
            publish(summary)
            write.assert_not_called()
            publish(report([], [], [], {}))
            self.assertNotIn('[2쪽]', issue['body'])
            self.assertIn('직접 기록', comments[0]['body'])
            self.assertNotIn('/pull/', comments[1]['body'])

    def test_damaged_or_closed_board_is_not_overwritten(self):
        for body in ['메모만', END + START, START + START + END]:
            with self.assertRaises(ValueError):
                updated_body({'body': body, 'state': 'open'}, 'new')
        with self.assertRaises(ValueError):
            updated_body({'body': START + END, 'state': 'closed'}, 'new')
