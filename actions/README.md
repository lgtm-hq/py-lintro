# Public GitHub Actions

This directory holds Lintro's public composite actions. The actions under
`.github/actions/` are internal. Pin each public action to the full commit SHA of its
release and keep the tag in the comment.

```yaml
- uses: lgtm-hq/py-lintro/actions/<name>@<sha> # actions-v2.x.y
```

Each stable CLI publication proposes [runtime.json](runtime.json) after PyPI upload and
image promotion. Review and merge that PR, then tag its merge commit with the next
`actions-v2.x.y` version. Start with `actions-v2.0.0` once the first action exists.
Action tags skip CLI publication.

Action scripts read one pin at a time, for example
`python3 -I "$GITHUB_ACTION_PATH/../_lib/runtime.py" lintro`. The reader validates the
whole manifest and exits with status 2 on invalid input.

## Renovate

Merge these entries into the consumer's Renovate configuration. The custom manager owns
the three paths because the native manager can interpret the prefixed tag as a branch.
Each update replaces the full SHA and its tag together.

```json
{
  "customManagers": [
    {
      "customType": "regex",
      "managerFilePatterns": ["/^\\.github/workflows/.*\\.ya?ml$/"],
      "matchStrings": [
        "uses: +lgtm-hq/py-lintro/actions/(?<depName>commit-message|review|check)@(?<currentDigest>[a-f0-9]{40}) +# +(?<currentValue>actions-v2\\.[0-9]+\\.[0-9]+)(?:\\s|$)"
      ],
      "packageNameTemplate": "lgtm-hq/py-lintro",
      "datasourceTemplate": "github-tags",
      "versioningTemplate": "regex:^actions-v(?<major>2)\\.(?<minor>[0-9]+)\\.(?<patch>[0-9]+)$"
    }
  ],
  "packageRules": [
    {
      "matchManagers": ["github-actions"],
      "matchPackageNames": ["lgtm-hq/py-lintro"],
      "enabled": false
    },
    {
      "matchManagers": ["custom.regex"],
      "matchPackageNames": ["lgtm-hq/py-lintro"],
      "groupName": "Lintro actions"
    }
  ]
}
```
