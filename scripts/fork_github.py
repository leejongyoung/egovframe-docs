"""GitHub access shared by the fork's scheduled issue jobs."""

import json
import os
import re
import subprocess

FORK = os.environ.get('GITHUB_REPOSITORY', 'leejongyoung/egovframe-docs')
UPSTREAM = os.environ.get('UPSTREAM_REPOSITORY', 'eGovFramework/egovframe-docs')
MONITOR_ISSUE = int(os.environ.get('MONITOR_ISSUE', '51'))
PR_URL_RE = re.compile(rf'github\.com/{re.escape(UPSTREAM)}/pull/(\d+)')


def gh_json(args):
    return json.loads(subprocess.check_output(['gh', *args], text=True))


def pages(path):
    return gh_json(['api', '--paginate', '--slurp', path])


def work_issues():
    # The permanent monitor lists PRs for observation, not for auto-closing.
    for page in pages(f'repos/{FORK}/issues?state=open&per_page=100'):
        for issue in page:
            if 'pull_request' not in issue and issue['number'] != MONITOR_ISSUE:
                yield issue
