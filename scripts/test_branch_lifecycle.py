import unittest

from branch_lifecycle import Context, busy_refs


class LifecycleTests(unittest.TestCase):
    def test_protect_local_bases_and_only_our_heads_across_both_repositories(self):
        def pull(owner, name, base):
            repo = {'full_name': owner} if owner else None
            return {'head': {'repo': repo, 'ref': name}, 'base': {'ref': base}}

        local = [pull('other/docs', 'fix/foreign', 'fix/stack'), pull('me/docs', 'fix/a', 'work')]
        upstream = [pull('Me/docs', 'upstream-submit/1', 'main'), pull(None, 'deleted', 'main')]
        self.assertEqual(busy_refs('me/docs', local, upstream),
                         {'fix/stack', 'work', 'fix/a', 'upstream-submit/1'})

    def test_never_publish_upstream_or_in_preview(self):
        ctx = Context('.', 'main', 1, False)
        with self.assertRaises(ValueError):
            ctx.api(f'repos/{ctx.fork}/pulls', base='work')
        ctx.publish = True
        with self.assertRaises(ValueError):
            ctx.api(f'repos/{ctx.upstream}/pulls', base='main')

    def test_report_only_new_warnings_and_recovery(self):
        comments = []
        ctx = Context('.', 'main', 1, True)
        ctx.items = lambda path: comments
        ctx.api = lambda path, body: comments.append({'user': {'login': 'github-actions[bot]'}, 'body': body})
        ctx.warnings.append('5.0.x diverged')
        ctx.report()
        ctx.report()
        ctx.warnings.clear()
        ctx.report()
        self.assertEqual(len(comments), 2)
        self.assertIn('5.0.x diverged', comments[0]['body'])
        self.assertIn('확인할 분기·충돌이 없습니다.', comments[1]['body'])
