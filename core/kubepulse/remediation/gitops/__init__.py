"""Pull-request mode (api.md "Pull requests"; config.md "Pull-request mode").

- `repo`: the configured repository (`remediation.gitops.repo`) and repository URL comparison.
- `hosts`: GitHub (REST v3) and GitLab (REST v4) behind one interface, over https only.
- `mapping`: where the patch target lives in the repository (Argo CD, Flux, `pathMapping`).
- `jsonpatch`: RFC 6902 on plain values, and strategic-merge patches as operations.
- `yamledit`: the patch applied to one document of a YAML file, keeping comments and layout.
- `text`: the PR title, body and commit message (redacted).

Nothing here talks to a cluster: the only network peer is the configured Git host.
"""
