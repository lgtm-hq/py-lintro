# Generated npm and pnpm shims

Verbatim output of the shim generators, used by
`tests/unit/tools/core/test_generated_npm_shims.py` to check that
`lintro/tools/core/npm_shim_parser.py` reads exactly the shapes real installs contain
(#3758). Do not edit these files; regenerate them instead.

| Directory                   | Generator                 | Shim location        | Target                                                              |
| --------------------------- | ------------------------- | -------------------- | ------------------------------------------------------------------- |
| `npm-cmd-shim-2.1.0-local`  | `cmd-shim` 2.1.0          | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `npm-cmd-shim-3.0.3-local`  | `cmd-shim` 3.0.3 (npm 6)  | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `npm-cmd-shim-4.1.0-local`  | `cmd-shim` 4.1.0 (npm 7)  | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `npm-cmd-shim-6.0.3-local`  | `cmd-shim` 6.0.3          | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `npm-cmd-shim-9.0.2-local`  | `cmd-shim` 9.0.2          | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `npm-cmd-shim-9.0.2-global` | `cmd-shim` 9.0.2          | npm prefix (Windows) | `node_modules/vue-tsc/bin/vue-tsc.js`                               |
| `pnpm-cmd-shim-4.3.0-local` | `@zkochan/cmd-shim` 4.3.0 | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `pnpm-cmd-shim-5.4.1-local` | `@zkochan/cmd-shim` 5.4.1 | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `pnpm-cmd-shim-6.0.0-store` | `@zkochan/cmd-shim` 6.0.0 | `node_modules/.bin`  | `../.pnpm/vue-tsc@3.3.14_typescript@6.0.3/node_modules/vue-tsc/...` |
| `pnpm-cmd-shim-7.0.0-local` | `@zkochan/cmd-shim` 7.0.0 | `node_modules/.bin`  | `../vue-tsc/bin/vue-tsc.js`                                         |
| `pnpm-cmd-shim-9.0.8-store` | `@zkochan/cmd-shim` 9.0.8 | `node_modules/.bin`  | same store path                                                     |

Each directory holds the generator's POSIX shell script (`vue-tsc`), Windows batch file
(`vue-tsc.cmd`) and PowerShell script (`vue-tsc.ps1`). They were produced with Node:
`require("cmd-shim")(target, shim)` for npm and
`require("@zkochan/cmd-shim").cmdShim(target, shim, { createCmdFile: true, createPwshFile: true })`
for pnpm, with `target` and `shim` laid out as in the table. The pnpm 9.0.8 shell script
ends with a `# cmd-shim-target=` comment naming the generation-time path; lintro ignores
it. Every version writes the script operand quoted whole (`"$basedir/../x.js"`); none
writes `"$basedir"/../x.js`.
