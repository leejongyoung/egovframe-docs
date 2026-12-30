"""Report upstream PRs in the fork. Without --publish, only print the report."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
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
    # The Actions runner also recognizes legacy ##[commands] mid-line.
    text = text.replace('##[', '##［').replace('::', '：：')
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


def action_results(opened):
    if not opened:
        return {}
    heads = {pr['head']['sha'] for pr in opened}
    runs = defaultdict(list)

    def collect(batch):
        for run in batch:
            if run['head_sha'] in heads and run['event'] in ('pull_request', 'pull_request_target'):
                runs[run['head_sha']].append(run)

    # A GITHUB_TOKEN has 1,000 REST requests/hour per repository. For large
    # queues, scan the run index once instead of spending one request per PR.
    with ThreadPoolExecutor(max_workers=4) as pool:
        if len(heads) > 100:
            def fetch(page):
                return gh_json(['api', f'{API}/actions/runs?per_page=100&page={page}'])

            first = fetch(1)
            collect(first['workflow_runs'])
            for page in pool.map(fetch, range(2, (first['total_count'] + 99) // 100 + 1)):
                collect(page['workflow_runs'])
        else:
            def by_sha(sha):
                return pages(f'{API}/actions/runs?head_sha={sha}&per_page=100')

            for batches in pool.map(by_sha, heads):
                for batch in batches:
                    collect(batch['workflow_runs'])
    return {pr['number']: actions(pr, runs[pr['head']['sha']]) for pr in opened}


def own_pr(pr):
    return pr['user']['login'].casefold() == OWNER.casefold()


def literal(value):
    # Preserve whitespace and distinguish literal punctuation from lookalikes.
    text = repr(value).replace('`', r'\x60').replace('|', r'\x7c').replace('<', r'\x3c')
    return '`' + text.replace('##[', r'##\x5b').replace('::', r'\x3a\x3a') + '`'


def audit(opened, legacy_heads=()):
    # Monitor-only forks do not need to install the submission tools.
    from submission_policy import excluded, submission_branch

    violations = {}
    exceptions = set()
    for pr in opened:
        if not own_pr(pr):
            continue
        n = pr['number']
        head = pr['head']
        problems = []
        repo = (head['repo'] or {}).get('full_name', '')
        if repo.casefold() != FORK.casefold():
            problems.append(f'Head 저장소 불일치: {literal(repo)} (예상: {cell(FORK)})')
        if not submission_branch(head['ref']):
            # Renaming an open PR's head closes it. Only the reviewed revision is exempt.
            if (repo.casefold() == FORK.casefold()
                    and [f'{URL}/pull/{n}', head['ref'], head['sha']] in legacy_heads):
                exceptions.add(n)
            else:
                problems.append(f'upstream-submit 브랜치 아님: {literal(head["ref"])}')

        endpoint = f'{API}/pulls/{n}'
        forbidden = set()
        try:
            names = set()
            for page in pages(f'{endpoint}/files?per_page=100'):
                for change in page:
                    names.add(change['filename'])
                    if change.get('status') == 'renamed' and not change.get('previous_filename'):
                        problems.append('이름 변경 전 경로 확인 불가')
                    for path in (change['filename'], change.get('previous_filename')):
                        if path and excluded(path, FORK):
                            forbidden.add(path)
            # The list endpoint stops at 3,000 files. Check the PR detail
            # after pagination so a push during the scan also fails closed.
            detail = gh_json(['api', endpoint])
            if detail['head']['sha'] != head['sha']:
                exceptions.discard(n)
                problems.append('검사 중 Head 변경')
            expected = detail['changed_files']
            if len(names) != expected or expected > 3000:
                problems.append(f'변경 파일 목록 불완전: {len(names)}/{expected}')
        except (subprocess.CalledProcessError, json.JSONDecodeError):
            problems.append('GitHub 변경 파일 조회 실패')
        problems.extend(f'제외 경로: {literal(path)}' for path in sorted(forbidden))
        if problems:
            violations[n] = problems
    return violations, exceptions


def audit_cell(problems):
    # Bound a single row even when thousands of paths violate the policy.
    # Full details are always available in the job log.
    shown = [s if len(s) <= 300 else s[:300] + '…`' for s in problems[:5]]
    if shown != problems:
        shown.append(f'총 {len(problems)}건 · 전체 내용은 실행 로그 참조')
    return '<br>**제출 정책 위반**<br>' + '<br>'.join(shown)


def report(opened, closed, issues, results, violations=None, exceptions=()):
    references = defaultdict(set)
    for issue in issues:
        for number in PR_URL_RE.findall(issue['body'] or ''):
            references[int(number)].add(issue['number'])

    warning = f' · 제출 정책 위반 PR {len(violations)}건' if violations else ''
    if exceptions:
        warning += f' · 기존 제출 브랜치명 예외 {len(exceptions)}건'
    lines = [f'### 열린 PR {len(opened)}건{warning}', '',
             'PR | 작성자 | 대상 | Head | 현재 커밋의 PR Actions | 포크 이슈 본문 언급',
             '--- | --- | --- | --- | --- | ---']
    for pr in opened:
        n = pr['number']
        author = pr['user']['login']
        draft = '초안 · ' if pr['draft'] else ''
        refs = ', '.join(f'#{i}' for i in sorted(references[n])) or '—'
        alert = audit_cell(violations[n]) if violations and n in violations else ''
        if n in exceptions:
            alert += f'<br>기존 제출 브랜치명 예외: {literal(pr["head"]["ref"])}'
        lines.append(f"[{n}]({URL}/pull/{n}) {draft}{cell(pr['title'])} | "
                     f"{'**내 PR**' if own_pr(pr) else cell(author)} | {cell(pr['base']['ref'])} | "
                     f"`{pr['head']['sha'][:7]}`{alert} | {results[n]} | {refs}")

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


def split_report(summary, limit=52000):
    """Keep whole rows together and repeat table headings on overflow pages."""
    table, footer = summary.split('\n\n기록 없음은', 1)
    title, _, headings, rule, *rows = table.splitlines()
    header = f'{headings}\n{rule}\n'
    parts = []
    length = limit
    for row in rows:
        size = len(row.encode()) + 1
        if length + size > limit:
            parts.append([])
            length = len(header.encode())
        parts[-1].append(row)
        length += size
    tables = [header + '\n'.join(part) for part in parts]
    first = tables.pop(0) if tables else header.rstrip()
    return f'{title}\n\n{first}\n\n기록 없음은{footer}', tables


def write_body(path, method, body):
    raw = subprocess.check_output(['gh', 'api', path, '-X', method, '--input', '-'],
                                  input=json.dumps({'body': body}), text=True)
    return json.loads(raw)


def publish(summary):
    issue = gh_json(['api', BOARD])
    updated_body(issue, '')  # Validate before writing any overflow comments.
    main, tables = split_report(summary)
    changed = False
    marker = '<!-- upstream-pr-monitor:page:'
    if tables or marker in issue['body']:
        comments = {c['body'].splitlines()[0]: c
                    for page in pages(f'{BOARD}/comments?per_page=100') for c in page
                    if c['user']['login'] == 'github-actions[bot]' and c['body'].startswith(marker)}
        links = []
        for number, table in enumerate(tables, 2):
            tag = f'{marker}{number} -->'
            body = f'{tag}\n### 열린 PR · {number}쪽\n\n{table}'
            comment = comments.pop(tag, None)
            if not comment:
                comment = write_body(f'{BOARD}/comments', 'POST', body)
                changed = True
            elif comment['body'] != body:
                write_body(f"repos/{FORK}/issues/comments/{comment['id']}", 'PATCH', body)
                changed = True
            links.append(f"[{number}쪽]({comment['html_url']})")
        for tag, comment in comments.items():
            retired = f'{tag}\n목록이 줄어 현재 사용하지 않는 페이지입니다.'
            if comment['body'] != retired:
                write_body(f"repos/{FORK}/issues/comments/{comment['id']}", 'PATCH', retired)
                changed = True
        if links:
            nav = f"{marker}index -->\n열린 PR 이어보기: " + ' · '.join(links)
            main = main.replace('\n\n', f'\n\n{nav}\n\n', 1)
    updated = updated_body(issue, main)
    if updated != issue['body']:
        write_body(BOARD, 'PATCH', updated)
        changed = True
    print(f'#{MONITOR_ISSUE}: {"updated" if changed else "unchanged"}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publish', action='store_true')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--monitor-only', action='store_true',
                      help='skip submission branch and changed-file checks on this fork')
    mode.add_argument('--legacy-head', nargs=3, action='append', default=[],
                      metavar=('PR_URL', 'BRANCH', 'FULL_SHA'),
                      help='report a reviewed open PR as a branch-name exception at this exact revision')
    args = parser.parse_args()
    opened = [pr for page in pages(f'{API}/pulls?state=open&per_page=100') for pr in page]
    bad, exceptions = ({}, set()) if args.monitor_only else audit(opened, args.legacy_head)
    for number in sorted(exceptions):
        print(f'PR {number} 기존 제출 브랜치명 예외: {URL}/pull/{number}')
    for number, problems in bad.items():
        for problem in problems:
            print(f'PR {number} 제출 정책 위반: {problem}')
    closed = gh_json(['api', f'{API}/pulls?state=closed&sort=updated&direction=desc&per_page=10'])
    results = action_results(opened)
    summary = report(opened, closed, work_issues(), results, bad, exceptions)
    if args.publish:
        publish(summary)
    else:
        print(summary)
    if bad:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
