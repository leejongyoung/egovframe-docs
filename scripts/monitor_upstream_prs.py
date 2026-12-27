"""Report upstream PRs in the fork. Without --publish, only print the report."""

import argparse
from collections import defaultdict
import json
import subprocess

from fork_github import FORK, MONITOR_ISSUE, PR_URL_RE, UPSTREAM, gh_json, pages, work_issues

OWNER = FORK.split('/')[0]
API = f'repos/{UPSTREAM}'
URL = f'https://github.com/{UPSTREAM}'
BOARD = f'repos/{FORK}/issues/{MONITOR_ISSUE}'
START = '<!-- upstream-pr-monitor:start -->'
END = '<!-- upstream-pr-monitor:end -->'


def cell(value):
    # Titles and branch names come from other contributors. Keep them literal.
    text = ' '.join(value.split()).replace('`', 'ˋ').replace('|', '｜').replace('<', '＜')
    return f'`{text}`'


def actions(pr, runs):
    head = pr['head']
    latest = {}
    # Startup failures may have no check run AND an empty pull_requests array.
    for run in runs:
        if run['event'] not in ('pull_request', 'pull_request_target'):
            continue
        if run['head_sha'] != head['sha'] or run['head_branch'] != head['ref']:
            continue
        if not head['repo'] or not run['head_repository'] or run['head_repository']['id'] != head['repo']['id']:
            continue
        if run['pull_requests'] and not any(p['number'] == pr['number'] for p in run['pull_requests']):
            continue
        key = run['workflow_id']
        if key not in latest or run['id'] > latest[key]['id']:
            latest[key] = run
    links = []
    for key in sorted(latest):
        run = latest[key]
        name = run['path'].split('/')[-1]
        status = run['conclusion'] or run['status']
        links.append(f"[{cell(name)} {status}]({URL}/actions/runs/{run['id']})")
    return '<br>'.join(links) or '기록 없음'


def report(opened, closed, issues, results):
    references = defaultdict(set)
    for issue in issues:
        for number in PR_URL_RE.findall(issue['body'] or ''):
            references[int(number)].add(issue['number'])

    lines = [f'### 열린 PR {len(opened)}건', '',
             'PR | 작성자 | 대상 | Head | 현재 커밋의 PR Actions | 포크 이슈 본문 언급',
             '--- | --- | --- | --- | --- | ---']
    for pr in opened:
        n = pr['number']
        author = pr['user']['login']
        draft = '초안 · ' if pr['draft'] else ''
        refs = ', '.join(f'#{i}' for i in sorted(references[n])) or '—'
        lines.append(f"[{n}]({URL}/pull/{n}) {draft}{cell(pr['title'])} | "
                     f"{'**내 PR**' if author == OWNER else cell(author)} | {cell(pr['base']['ref'])} | "
                     f"`{pr['head']['sha'][:7]}` | {results[n]} | {refs}")

    lines += ['', '기록 없음은 성공을 의미하지 않습니다. 실행 링크에서 세부 결과를 확인하세요.', '',
              '### 최근 갱신된 종료 PR (최대 10건)', '']
    for pr in closed:
        state = '병합' if pr['merged_at'] else '미병합 종료'
        lines.append(f"- {pr['closed_at'][:10]} · {state} · [{pr['number']}]({URL}/pull/{pr['number']}) {cell(pr['title'])}")
    return '\n'.join(lines).rstrip()


def updated_body(issue, summary):
    body = issue['body'] or ''
    if (issue['state'] != 'open' or 'pull_request' in issue or body.count(START) != 1
            or body.count(END) != 1 or body.index(START) > body.index(END)):
        raise ValueError('Check the monitor issue and its section markers before updating')
    return body.partition(START)[0] + START + '\n' + summary + '\n' + END + body.partition(END)[2]


def publish(summary):
    issue = gh_json(['api', BOARD])
    updated = updated_body(issue, summary)
    if updated == issue['body']:
        print(f'#{MONITOR_ISSUE}: unchanged')
        return
    subprocess.run(['gh', 'api', BOARD, '-X', 'PATCH', '--input', '-', '--silent'],
                   input=json.dumps({'body': updated}), text=True, check=True)
    print(f'#{MONITOR_ISSUE}: updated')


def invalid_heads(opened):
    return [pr['number'] for pr in opened if pr['user']['login'] == OWNER
            and not pr['head']['ref'].startswith('upstream-submit/')]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publish', action='store_true')
    args = parser.parse_args()
    opened = [pr for page in pages(f'{API}/pulls?state=open&per_page=100') for pr in page]
    bad = invalid_heads(opened)
    if bad:
        print('::error::일회용 upstream-submit/* 브랜치가 아닌 내 PR:', bad)
    closed = gh_json(['api', f'{API}/pulls?state=closed&sort=updated&direction=desc&per_page=10'])
    results = {}
    for pr in opened:
        path = f"{API}/actions/runs?head_sha={pr['head']['sha']}&per_page=100"
        runs = (run for page in pages(path) for run in page['workflow_runs'])
        results[pr['number']] = actions(pr, runs)
    summary = report(opened, closed, work_issues(), results)
    if args.publish:
        publish(summary)
    else:
        print(summary)
    if bad:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
