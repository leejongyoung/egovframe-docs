"""Preview selected merged fork PRs on the live upstream base; publish only on request."""

import argparse
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile

from submission_policy import excluded


PREFIX = 'upstream-submit'
DIFF = ('--no-renames', '--no-ext-diff', '--no-textconv', '--no-color')


def number(value):
    if not re.fullmatch('[1-9][0-9]*', value):
        raise argparse.ArgumentTypeError('expected a positive decimal number')
    return int(value)


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('fork')
    parser.add_argument('upstream')
    parser.add_argument('source')
    parser.add_argument('base')
    parser.add_argument('--pr', type=number, action='append', required=True,
                        help='merged fork PR number (repeat to batch in merge order)')
    parser.add_argument('--issue', type=number, action='append', default=[],
                        help='fork issue referenced by the PR body (repeatable; required to publish)')
    parser.add_argument('--title', required=True)
    parser.add_argument('--body-file', type=Path)
    parser.add_argument('--draft', action='store_true')
    parser.add_argument('--publish', action='store_true', help='push a new head and open an upstream PR')
    args = parser.parse_args(argv)
    for repo in (args.fork, args.upstream):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+', repo) or repo.endswith(('/.', '/..')):
            parser.error('expected a GitHub owner/repository')
    if args.fork.lower() == args.upstream.lower():
        parser.error('fork and upstream must differ')
    tracks = {('work', 'main'), ('work', 'master')}
    if args.upstream.lower() == 'egovframework/egovframe-docs':
        tracks.add(('work-hugo-project', 'hugo-project'))
    if (args.source, args.base) not in tracks:
        parser.error('invalid integration/upstream branch pair')
    if len(set(args.pr)) != len(args.pr) or len(set(args.issue)) != len(args.issue):
        parser.error('duplicate PR or issue number')
    if args.publish and not args.issue:
        parser.error('--publish requires --issue')
    if not args.title.strip():
        parser.error('empty title')
    return args


def api(path, **payload):
    command = ['gh', 'api', '--hostname', 'github.com', 'repos/' + path]
    if payload:
        command.extend(['--method', 'POST', '--input', '-'])
    return json.loads(subprocess.check_output(command, input=json.dumps(payload).encode() if payload else None))


def git(*args, data=None, index=None):
    # A sparse checkout must not hide paths from the disposable index or final audit.
    command = ['git', '--no-replace-objects', '-c', 'core.sparseCheckout=false',
               '-c', 'index.sparse=false', *args]
    env = dict(os.environ, GIT_INDEX_FILE=index) if index else None
    return subprocess.check_output(command, input=data, env=env)


def check_origin(fork):
    pattern = rf'(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/){re.escape(fork)}(?:\.git)?/?'
    for options in ([], ['--push']):
        urls = git('remote', 'get-url', '--all', *options, 'origin').decode().splitlines()
        if len(urls) != 1 or not re.fullmatch(pattern, urls[0], re.I):
            raise ValueError(f'origin must fetch and push only to github.com/{fork}')


def remote_heads(remote, *names):
    refs = git('ls-remote', '--heads', remote, *('refs/heads/' + name for name in names))
    return {ref[11:]: sha for sha, ref in (line.split('\t') for line in os.fsdecode(refs).splitlines())}


def fetch(remote, branch, *heads):
    # Pin the advertised commit, not a possibly stale local mirror or a shared FETCH_HEAD.
    sha = remote_heads(remote, branch).get(branch)
    if not sha:
        raise ValueError(f'{remote} has no branch {branch}')
    git('fetch', '--no-tags', '--no-write-fetch-head', '--no-recurse-submodules', '--refmap=',
        remote, sha, *heads)
    return sha


def branch_name(heads):
    if PREFIX in heads:
        separator = '-'
    elif any(name.startswith(PREFIX + '/') for name in heads):
        separator = '/'
    else:
        return PREFIX
    while True:
        name = PREFIX + separator + secrets.token_hex(6)
        if name not in heads and not any(head.startswith(name + '/') for head in heads):
            return name


def pull_request(fork, source, n):
    pr = api(f'{fork}/pulls/{n}')
    if (pr['number'] != n or not pr['merged'] or pr['base']['ref'] != source
            or pr['base']['repo']['full_name'].lower() != fork.lower()):
        raise ValueError(f'#{n} must be merged into {fork}:{source}')
    for sha in (pr['merge_commit_sha'], pr['head']['sha']):
        if not re.fullmatch('[0-9a-f]{40}', sha or ''):
            raise ValueError(f'invalid commit for #{n}')
    return pr


def check_issues(fork, prs, issues):
    linked = set()
    for issue in issues:
        n = issue['number']
        if 'pull_request' in issue or issue['html_url'].lower() != f'https://github.com/{fork}/issues/{n}'.lower():
            raise ValueError(f'#{n} is not a fork issue')
        repo = re.escape(fork)
        reference = re.compile(rf'(?<![\w./#-])(?:(?:{repo})?#{n}|https://github\.com/{repo}/issues/{n})(?!\w)', re.I)
        matches = {pr['number'] for pr in prs if issue['created_at'] <= pr['created_at']
                   and reference.search(pr['body'] or '')}
        if not matches:
            raise ValueError(f'fork issue #{n} must predate and be referenced by a selected PR')
        linked.update(matches)
    missing = {pr['number'] for pr in prs} - linked
    if missing:
        raise ValueError(f'reference a supplied fork issue in each PR body; missing: {sorted(missing)}')


def ordered_prs(tip, prs):
    # Reachability alone would also admit merges made on unrelated side branches.
    selected = {pr['merge_commit_sha']: pr for pr in prs}
    history = git('rev-list', '--first-parent', tip).decode().splitlines()
    ordered = [selected[sha] for sha in reversed(history) if sha in selected]
    if len(ordered) != len(prs):
        raise ValueError('PR merges must be distinct commits on the integration first-parent history')
    return ordered


def merge_parent(pr):
    merge, head = pr['merge_commit_sha'], pr['head']['sha']
    parents = git('rev-list', '--parents', '-1', merge).decode().split()[1:]
    if len(parents) == 2 and parents[1] == head:
        return parents[0]
    if len(parents) == 1:
        # GitHub reports only the LAST commit for a rebase merge. Accept a squash
        # only when its entire raw blob/mode delta matches the reviewed PR.
        parent = parents[0]
        bases = git('merge-base', '--all', parent, head).decode().split()
        raw = ('diff-tree', '-r', '-z', '--no-commit-id', '--no-abbrev', '--no-renames')
        if (len(bases) == 1 and int(git('rev-list', '--count', f'{parent}..{head}')) == pr['commits']
                and git(*raw, bases[0], head) == git(*raw, parent, merge)):
            return parent
    raise ValueError(f"ambiguous merge or rebase for PR #{pr['number']}")


def changed(before, after):
    paths = git('diff-tree', '-r', '-z', '--no-commit-id', '--name-only', '--no-renames', before, after)
    return {os.fsdecode(path) for path in paths.split(b'\0') if path}


def extra_deny():
    paths = {path.rstrip('/') for path in os.getenv('EXTRA_DENY', '').split()}
    if any(set(path.split('/')) & {'', '.', '..'} for path in paths):
        raise ValueError('EXTRA_DENY must list repository-relative files or directories')
    return paths


def prepare(fork, base, tip, prs, extra):
    allowed = set()
    with tempfile.TemporaryDirectory() as tmp:
        index = os.path.join(tmp, 'index')
        git('read-tree', base, index=index)
        for pr in ordered_prs(tip, prs):
            parent, merge = merge_parent(pr), pr['merge_commit_sha']
            paths = changed(parent, merge)
            keep = {p for p in paths if not excluded(p, fork)
                    and not any(p == x or p.startswith(x + '/') for x in extra)}
            if not keep:
                raise ValueError(f"no eligible changes in PR #{pr['number']}")
            if keep != paths:
                renames = git('diff-tree', '-r', '-z', '--no-commit-id', '-M', '--diff-filter=R',
                              '--name-status', parent, merge)
                fields = iter(os.fsdecode(renames).split('\0')[:-1])
                for _, old, new in zip(fields, fields, fields):
                    if (old in keep) != (new in keep):
                        raise ValueError(f'cannot split rename across exclusions: {old!r} -> {new!r}')
            for path in sorted(paths - keep):
                print(f'Excluded: {path!r}')
            # Apply only the merge delta. Copying entire files from work would
            # leak earlier, unselected edits even within an otherwise allowed file.
            patch = git('--literal-pathspecs', 'diff', '--binary', *DIFF,
                        '--src-prefix=a/', '--dst-prefix=b/', parent, merge, '--', *sorted(keep))
            git('apply', '--cached', '--3way', '--whitespace=nowarn', data=patch, index=index)
            allowed.update(keep)
        tree = git('write-tree', index=index).decode().strip()
    result = changed(base, tree)
    if not result or not result <= allowed:
        raise ValueError('empty submission or unexpected paths in the final diff')
    # Homebrew shares some files between the two repositories. A path filter
    # alone cannot keep fork-only sections out of those otherwise valid files.
    if fork.lower().endswith('/homebrew-egovframe'):
        sections = git('diff', *DIFF, '--text', '-U0', '-Gwork-only:(start|end)', base, tree)
        if re.search(rb'^\+.*work-only:(?:start|end)', sections, re.M):
            raise ValueError('work-only sections must not be submitted')
    return tree


def push(commit, name):
    ref = 'refs/heads/' + name
    # An empty lease means the ref must not exist, even if another process
    # creates it at a fast-forwardable ancestor between ls-remote and push.
    status = git('push', '--porcelain', '--no-follow-tags', '--recurse-submodules=no',
                 f'--force-with-lease={ref}:', 'origin', f'{commit}:{ref}')
    if not any(line.startswith(b'*\t') for line in status.splitlines()):
        raise ValueError('submission head already exists')


def publish(args, tree, base, name, body):
    commit = git('commit-tree', tree, '-p', base, data=(args.title + '\n').encode()).decode().strip()
    push(commit, name)
    print(f'Pushed {args.fork}:{name} ({commit})', flush=True)
    created = api(f'{args.upstream}/pulls', base=args.base, head=f"{args.fork.split('/')[0]}:{name}",
                  title=args.title, body=body, draft=args.draft)
    url = created['html_url']
    print(url, flush=True)
    failed = []
    for n in args.issue + args.pr:
        try:
            api(f'{args.fork}/issues/{n}/comments', body=f'업스트림 PR을 제출했습니다: {url}')
        except subprocess.CalledProcessError:
            failed.append(n)
    if failed:
        raise ValueError(f'{url} created; record this URL manually on fork items {failed}')


def main(argv=None):
    args = arguments(argv)
    text = args.body_file.read_text(encoding='utf-8') if args.body_file else ''
    links = [f'https://github.com/{args.fork}/pull/{n}' for n in args.pr]
    links.extend(f'https://github.com/{args.fork}/issues/{n}' for n in args.issue)
    body = (text.rstrip() + '\n\nFork references:\n' + '\n'.join('- ' + link for link in links)).lstrip()
    os.chdir(os.fsdecode(git('rev-parse', '--show-toplevel')).rstrip('\n'))
    check_origin(args.fork)
    if git('rev-parse', '--is-shallow-repository').strip() == b'true':
        raise ValueError('full history required; unshallow this clone first')
    prs = [pull_request(args.fork, args.source, n) for n in args.pr]
    if args.issue:
        check_issues(args.fork, prs, [api(f'{args.fork}/issues/{n}') for n in args.issue])
    upstream = f'https://github.com/{args.upstream}.git'
    tip = fetch('origin', args.source, *(pr['head']['sha'] for pr in prs))
    base = fetch(upstream, args.base)
    tree = prepare(args.fork, base, tip, prs, extra_deny())
    name = branch_name(remote_heads('origin', PREFIX + '*'))
    print(f'{args.fork}:{name} -> {args.upstream}:{args.base} ({base})\n{args.title}\n{body}', flush=True)
    subprocess.run(['git', '--no-replace-objects', 'diff', *DIFF, '--stat', '--patch', base, tree], check=True)
    if not args.publish:
        print('Preview only. Review the diff, then supply --issue and --publish to submit.')
        return
    if remote_heads(upstream, args.base).get(args.base) != base:
        raise ValueError('upstream moved; preview again')
    publish(args, tree, base, name, body)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f'Submission failed: {error}')
