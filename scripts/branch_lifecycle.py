"""Maintain trusted fork refs without checking out or running code from either remote."""

import argparse
import json
import os
import subprocess
import tempfile

import branch_cleanup
import mirror_sync
from fork_github import FORK, UPSTREAM, pages


def busy_refs(fork, local, upstream):
    busy = {pr['base']['ref'] for pr in local}
    for pr in (*local, *upstream):
        head = pr['head']
        if head['repo'] and head['repo']['full_name'].casefold() == fork.casefold():
            busy.add(head['ref'])
    return busy


class Context:
    def __init__(self, directory, base, issue, publish):
        self.directory = directory
        self.fork, self.upstream = FORK, UPSTREAM
        self.base, self.issue, self.publish = base, issue, publish
        self.board = f'repos/{self.fork}/issues/{issue}'
        self.messages = []
        self.warnings = []

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.directory, text=True, check=True,
                              capture_output=True).stdout.strip()

    def api(self, path, **payload):
        args = ['gh', 'api', path]
        if payload:
            if not self.publish or path not in (self.board + '/comments', f'repos/{self.fork}/pulls'):
                raise ValueError('Only fork comments and sync PRs are writable')
            args.extend(['--input', '-'])
        return json.loads(subprocess.check_output(args, input=json.dumps(payload) if payload else None,
                                                  text=True))

    @staticmethod
    def items(path):
        for page in pages(path):
            yield from page

    def refresh_busy(self):
        self.local_pulls = list(self.items(f'repos/{self.fork}/pulls?state=open&per_page=100'))
        remote = self.items(f'repos/{self.upstream}/pulls?state=open&per_page=100')
        self.busy = busy_refs(self.fork, self.local_pulls, remote)

    def prepare(self):
        board = self.api(self.board)
        if 'pull_request' in board or board['state'] != 'open':
            raise ValueError('Reopen the tracking issue before scheduling maintenance')
        self.git('init', '--bare', '--quiet')
        self.git('config', 'user.name', 'github-actions[bot]')
        self.git('config', 'user.email', '41898282+github-actions[bot]@users.noreply.github.com')
        for remote, repo in [('origin', self.fork), ('upstream', self.upstream)]:
            self.git('remote', 'add', remote, f'https://github.com/{repo}.git')
        self.git('remote', 'set-url', '--push', 'upstream', 'DISABLED')
        self.heads, self.protected = {}, set()
        for ref in self.items(f'repos/{self.fork}/branches?per_page=100'):
            self.heads[ref['name']] = ref['commit']['sha']
            if ref['protected']:
                self.protected.add(ref['name'])
        self.refs = {ref['name']: ref['commit']['sha'] for ref in
                     self.items(f'repos/{self.upstream}/branches?per_page=100')}
        self.refresh_busy()

    def log(self, message):
        print(message)
        self.messages.append(message)

    def warn(self, message):
        print('::warning::' + message)
        self.warnings.append(message)

    def report(self):
        if not self.publish:
            return
        marker = '<!-- fork-branch-lifecycle -->'
        previous = None
        for comment in self.items(self.board + '/comments?per_page=100'):
            if comment['user']['login'] == 'github-actions[bot]' and comment['body'].startswith(marker):
                previous = comment['body']
        status = self.warnings or ['확인할 분기·충돌이 없습니다.']
        body = marker + '\n### 브랜치 동기화 관제\n\n' + '\n'.join('- ' + s for s in status)
        # Report transitions, not another identical notification on each schedule.
        changes = [m for m in self.messages if m != 'No verified branches to delete.']
        if changes:
            body += '\n\n' + '\n'.join('- ' + m for m in changes)
        if previous and previous.split('\n\n[실행 기록]')[0] == body:
            return
        run_id = os.environ.get('GITHUB_RUN_ID')
        if run_id:
            body += f'\n\n[실행 기록](https://github.com/{self.fork}/actions/runs/{run_id})'
        self.api(self.board + '/comments', body=body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', choices=['main', 'master'], required=True)
    parser.add_argument('--issue', type=int, required=True)
    parser.add_argument('--publish', action='store_true')
    args = parser.parse_args()
    if args.publish and (os.environ.get('GITHUB_REF') != 'refs/heads/work' or
                         os.environ.get('GITHUB_EVENT_NAME') not in ('schedule', 'workflow_dispatch')):
        parser.error('Publishing requires a scheduled or manual work run')
    with tempfile.TemporaryDirectory() as directory:
        ctx = Context(directory, args.base, args.issue, args.publish)
        ctx.prepare()
        try:
            mirror_sync.run(ctx)
            branch_cleanup.run(ctx)
        except subprocess.CalledProcessError as error:
            ctx.warn(f'{error.cmd[0]} {error.cmd[1]} 실패 (종료 코드 {error.returncode}). 실행 기록을 확인하세요.')
            raise
        finally:
            ctx.report()
        if ctx.warnings:
            raise SystemExit('Manual review required; see branch tracking issue')


if __name__ == '__main__':
    main()
