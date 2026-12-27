# Fork preview

See [`AGENTS.md`](../AGENTS.md) at the repo root for the full branch model
(two tracks, four branch roles), the fork-first PR workflow, and the
upstream-submission script. This file is a quick reference for the content
track specifically.

`main` is a pure mirror of upstream `main`, kept in sync by
`.github/workflows/sync-upstream-mirrors.yml` (daily + manual
`workflow_dispatch`, fast-forward only). Work on `work` instead, and review
changes via the **Fork Hugo preview** workflow, which builds an HTML
artifact on every push/PR to `work`. The live GitHub Pages site at
<https://leejongyoung.github.io/egovframe-docs/> is published on pushes to
`work-hugo-project`, using that branch's theme and the stable `main`
documentation. The `gh-pages` output branch belongs only to this fork.

For an immediate local preview, install Hugo 0.172.4 (standard) and run:

```sh
./scripts/preview_fork.sh
```

This renders the current checkout, including uncommitted document changes,
at <http://127.0.0.1:8888/>, using the Hugo layout from `origin/hugo-project`.

Preview the selected merged fork PRs before publishing, for example
`scripts/open_upstream_pr.sh work main --pr 48 --issue 45 --title "Fix diagram labels"`.
See `AGENTS.md` for the two tracks and the explicit publish step.
