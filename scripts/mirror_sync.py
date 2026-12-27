"""Fast-forward official mirrors; propose, never push, changes to work branches."""

import re
import subprocess


def fetch(ctx, remote, *shas):
    # Pin the snapshot, not a branch that may have moved since discovery.
    ctx.git('fetch', '--no-tags', '--no-write-fetch-head', '--no-recurse-submodules',
            '--filter=blob:none', '--refmap=', remote,
            *(f'{sha}:refs/mirror-sync/{sha}' for sha in shas))


def workflows(ctx, sha):
    return ctx.git('ls-tree', sha, '--', '.github/workflows')


def update(ctx, name, target):
    old = ctx.heads.get(name)
    if old == target:
        return True
    if name in ctx.protected or name in ctx.busy:
        ctx.warn(f'{name}: 보호 설정 또는 열린 PR이 있어 미러 갱신을 보류했습니다.')
        return False

    fetch(ctx, 'upstream', target)
    if old:
        fetch(ctx, 'origin', old)
        try:
            ctx.git('merge-base', '--is-ancestor', old, target)
        except subprocess.CalledProcessError as error:
            if error.returncode != 1:
                raise
            ctx.warn(f'{name}: 미러 {old}와 원본 {target}의 이력이 달라 fast-forward할 수 없습니다.')
            return False

    # Do not install unseen workflows. A new maintenance ref can reuse the
    # default mirror's workflow tree, or have no workflows at all.
    tree = workflows(ctx, target)
    baseline = old or ctx.heads.get(ctx.base)
    if not old and tree and baseline:
        fetch(ctx, 'origin', baseline)
    if (old or tree) and (not baseline or tree != workflows(ctx, baseline)):
        ctx.warn(f'{name}: .github/workflows 변경은 수동 검토가 필요합니다. 원본: {target}')
        return False

    if ctx.publish:
        ctx.refresh_busy()
        if name in ctx.busy:
            ctx.warn(f'{name}: 새 PR이 열려 미러 갱신을 보류했습니다.')
            return False
        ref = 'refs/heads/' + name
        # The ancestry check above permits only FF. The exact lease also
        # rejects a concurrent rewind, deletion, or creation of a missing ref.
        try:
            ctx.git('push', '--porcelain', '--no-follow-tags', '--recurse-submodules=no',
                    f'--force-with-lease={ref}:{old or ""}', 'origin', f'{target}:{ref}')
        except subprocess.CalledProcessError:
            ctx.warn(f'{name}: 미러 갱신 실패. 브랜치 변경 여부와 GitHub 권한을 확인하세요.')
            return False
        ctx.heads[name] = target
    action = '갱신' if old else '생성'
    ctx.log(f'{name}: 미러 {action}{"" if ctx.publish else " 예정"} → {target}')
    return True


def sync_pull(ctx, name, work):
    for pull in ctx.local_pulls:
        head = pull['head']
        if (pull['base']['ref'] == work and head['ref'] == name and head['repo']
                and head['repo']['full_name'].casefold() == ctx.fork.casefold()):
            return pull


def conflicts(ctx, base, head, fetched, pull):
    # Avoid re-downloading divergent histories on every run of an open PR.
    # GitHub can return null while it computes the merge in the background.
    if pull:
        detail = ctx.api(f'repos/{ctx.fork}/pulls/{pull["number"]}')
        if (detail['base']['sha'] == base and detail['head']['sha'] == head
                and detail['mergeable'] is not None):
            return not detail['mergeable']
    missing = (base,) if fetched else (base, head)
    fetch(ctx, 'origin', *missing)
    try:
        ctx.git('merge-tree', '--write-tree', '--no-messages', base, head)
    except subprocess.CalledProcessError as error:
        if error.returncode != 1:
            raise
        return True
    return False


def propose(ctx, name, work, head, fetched):
    base = ctx.heads.get(work)
    if not base:
        ctx.warn(f'{work}: 작업 브랜치가 없어 동기화 PR을 만들 수 없습니다.')
        return
    pull = sync_pull(ctx, name, work)
    label = f'{name} → {work}'
    if pull:
        ctx.log(f'{label}: {pull["html_url"]}')
    if base == head:
        return

    # Most work branches already contain the mirror. Query ancestry by ID
    # before downloading any history for a three-way merge check.
    try:
        comparison = ctx.api(f'repos/{ctx.fork}/compare/{base}...{head}?per_page=1')
    except subprocess.CalledProcessError:
        ctx.warn(f'{label}: GitHub 비교 실패. 두 브랜치의 공통 이력과 조회 권한을 확인하세요.')
        return
    if comparison['status'] in ('identical', 'behind'):
        return
    conflict = comparison['status'] == 'diverged' and conflicts(ctx, base, head, fetched, pull)
    note = '병합 충돌이 있습니다. 충돌을 해결한 뒤 검토하세요.' if conflict else '병합 전에 변경 사항을 검토하세요.'
    if not pull and ctx.publish:
        # The pulls API takes names, not SHAs. Don't propose a different tip
        # (e.g. fork-only commits pushed after the fast-forward check).
        source, destination = 'refs/heads/' + name, 'refs/heads/' + work
        refs = ctx.git('ls-remote', '--heads', 'origin', source, destination)
        live = {ref: sha for sha, ref in (line.split('\t') for line in refs.splitlines())}
        if live.get(source) != head or live.get(destination) != base:
            ctx.warn(f'{label}: 브랜치가 변경되어 동기화 PR 생성을 보류했습니다.')
            return
        body = (f'{ctx.upstream}의 `{name}` 미러를 `{work}`에 반영합니다.\n\n'
                f'원본 커밋: {head}\n\n{note}\n\nRefs: #{ctx.issue}')
        try:
            pull = ctx.api(f'repos/{ctx.fork}/pulls', head=name, base=work,
                           title=f'원본 동기화: {label}', body=body)
        except subprocess.CalledProcessError:
            ctx.warn(f'{label}: 동기화 PR 생성 실패. GitHub Actions의 PR 생성 권한을 확인하세요. {note}')
            return
        ctx.busy.update((name, work))
        ctx.local_pulls.append(pull)
        ctx.log(f'{label}: {pull["html_url"]}')
    elif not pull:
        ctx.log(f'{label}: 동기화 PR 생성 예정')
    if conflict:
        ctx.warn(f'{label}: {note}' + (f' {pull["html_url"]}' if pull else ''))


def run(ctx):
    tracks = {ctx.base: 'work'}
    if ctx.fork.casefold().endswith('/egovframe-docs'):
        tracks['hugo-project'] = 'work-hugo-project'
    tracks.update((name, None) for name in ctx.refs if re.fullmatch(r'[0-9]+\.[0-9]+\.x', name))
    for name, work in tracks.items():
        target = ctx.refs.get(name)
        if not target:
            ctx.warn(f'{name}: 원본 브랜치를 찾을 수 없습니다.')
            continue
        previous = ctx.heads.get(name)
        if update(ctx, name, target):
            if work:
                propose(ctx, name, work, target, previous != target)
        elif work and previous and sync_pull(ctx, name, work):
            # A live PR pins its source. Inspect the actual PR, not the newer
            # upstream revision which has deliberately not been pushed.
            propose(ctx, name, work, previous, False)
