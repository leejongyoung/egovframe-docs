import unittest

from monitor_upstream_prs import END, OWNER, START, URL, actions, invalid_heads, report, updated_body


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self.pr = dict(number=12, user={'login': OWNER}, base={'ref': 'main'}, draft=False,
                       head={'sha': 'abcdef123', 'repo': {'id': 2}, 'ref': 'upstream-submit/123'},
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

    def test_only_own_branch_is_subject_to_hygiene(self):
        bad = dict(self.pr, number=13, head={'ref': 'work'})
        other = dict(bad, number=14, user={'login': 'contributor'})
        self.assertEqual([13], invalid_heads([self.pr, bad, other]))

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

    def test_damaged_or_closed_board_is_not_overwritten(self):
        for body in ['메모만', END + START, START + START + END]:
            with self.assertRaises(ValueError):
                updated_body({'body': body, 'state': 'open'}, 'new')
        with self.assertRaises(ValueError):
            updated_body({'body': START + END, 'state': 'closed'}, 'new')
