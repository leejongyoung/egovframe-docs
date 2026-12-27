"""Retire verified fork topics and ended submissions, never the integration branches."""

from urllib.parse import quote, urlencode

from submission_policy import submission_branch


TOPICS = ('agent/', 'build/', 'chore/', 'ci/', 'codex/', 'docs/', 'feat/', 'feature/',
          'fix/', 'infra/', 'perf/', 'refactor/', 'style/', 'test/', 'topic/')
INTEGRATION = ('work', 'work-hugo-project')


def closed_pull(ctx, repo, name):
    # A reused branch name must not qualify on the strength of an older PR.
    query = urlencode({'state': 'closed', 'head': f"{ctx.fork.split('/')[0]}:{name}",
                       'sort': 'created', 'direction': 'desc', 'per_page': 1})
    pulls = ctx.api(f'repos/{repo}/pulls?{query}')
    if not pulls:
        return None
    pr = pulls[0]
    head, base = pr['head'], pr['base']
    if (pr['state'] == 'closed' and head['ref'] == name and head['sha'] == ctx.heads[name]
            and head['repo'] and head['repo']['full_name'].lower() == ctx.fork.lower()
            and base['repo'] and base['repo']['full_name'].lower() == repo.lower()):
        return pr
    return None


def integrated(ctx, topics):
    bases = {pr['base']['ref'] for pr in topics.values()}
    if not bases:
        return
    ctx.git('fetch', '--no-tags', '--no-recurse-submodules', '--filter=tree:0', '--refmap=',
            'origin', *(f'refs/heads/{base}:refs/cleanup/{base}' for base in sorted(bases)))
    for base in bases:
        # Squash merges retain the merge commit, not necessarily the topic tip.
        history = set(ctx.git('rev-list', f'refs/cleanup/{base}').splitlines())
        for name, pr in topics.items():
            if pr['base']['ref'] != base:
                continue
            if pr['merge_commit_sha'] in history:
                yield name, pr
            else:
                ctx.warn(f"Fork PR #{pr['number']} 병합 커밋이 {base} 이력에 없어 작업 브랜치를 보존했습니다.")


def recoverable(ctx, remote, pulls):
    # Check GitHub's retained PR refs, not local objects or the REST SHA alone.
    refs = {f"refs/pull/{pr['number']}/head": name for name, pr in pulls}
    if not refs:
        return
    output = ctx.git('ls-remote', '--refs', remote, *refs)
    advertised = {ref: sha for sha, ref in (line.split('\t') for line in output.splitlines())}
    for ref, name in refs.items():
        if advertised.get(ref) == ctx.heads[name]:
            yield name, ref
        else:
            ctx.warn(f'{remote} {ref}에서 동일한 커밋을 복구할 수 없어 브랜치를 보존했습니다.')


def run(ctx):
    topics, submissions = {}, {}
    for name in ctx.heads:
        if name in ctx.busy or name in ctx.protected or name in ctx.refs:
            continue
        if submission_branch(name):
            pr = closed_pull(ctx, ctx.upstream, name)
            if pr:
                submissions[name] = pr
        elif name.startswith(TOPICS):
            pr = closed_pull(ctx, ctx.fork, name)
            if (pr and pr['merged_at'] and pr['base']['ref'] in INTEGRATION
                    and pr['base']['ref'] in ctx.heads):
                topics[name] = pr

    verified = dict(recoverable(ctx, 'origin', integrated(ctx, topics)))
    verified.update(recoverable(ctx, 'upstream', submissions.items()))
    if ctx.publish and verified:
        ctx.refresh_busy()
        for name in ctx.busy:
            verified.pop(name, None)
    if not verified:
        ctx.log('No verified branches to delete.')
        return
    if ctx.publish:
        # Any concurrent push invalidates the whole batch, including deletions.
        leases = (f'--force-with-lease=refs/heads/{name}:{ctx.heads[name]}' for name in verified)
        ctx.git('push', '--atomic', *leases, 'origin', *(f':refs/heads/{name}' for name in verified))
    for name, ref in verified.items():
        remote = 'upstream' if name in submissions else 'origin'
        action = 'Deleted' if ctx.publish else 'Would delete'
        ctx.log(f'{action} {quote(name)} at {ctx.heads[name]} (recover: {remote} {ref})')
