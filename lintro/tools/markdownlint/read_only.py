"""Start markdownlint-cli2 so that a check cannot rewrite a file (#3974).

The ``markdownlint-cli2`` binary obeys a project's ``"fix": true`` and extra
``"globs"``, and no flag turns fixing off. It only wraps the package's exported
``main``. So the project's own launcher is started exactly as resolved, and
``NODE_OPTIONS`` makes Node (``BUN_OPTIONS`` makes Bun, where that is
``node``) load a script first that calls ``main`` as the
binary does, but with the two controls the binary does not offer, and then
ends the process. Output and exit codes are the same.

The targets follow ``--help``. If the script is not loaded, the binary prints
its help before it reads any configuration or file. A result counts only when
the script says that it finished (:data:`FINISHED`).
"""

from __future__ import annotations

import base64
import os
import re
import shutil
from collections.abc import Sequence

from lintro.tools.core.node_fallback import registry_fallback_spec

#: Printed last by a check that ran to its end, whatever it found.
FINISHED: str = "lintro: markdownlint-cli2 finished"
#: Printed when project code ended the process before that.
STOPPED: str = "markdownlint-cli2 stopped before it finished"

#: Runs in every Node process the launcher starts and acts only in the tool's
#: own, or, given to a registry runner's ``node``, on the package that runner
#: put first on ``PATH``. In order:
#:
#: - The targets are read before any project code can change them. A launcher
#:   that drops ``--help`` may drop them too, and the binary would then scan.
#: - The project's code starts its processes with the user's ``NODE_OPTIONS``.
#: - Project code that ends the process early must not look like a clean run.
#: - ``noGlobs`` drops a project's negated globs too, so they are passed on. As
#:   arguments CLI2 would turn some of their backslashes into slashes with
#:   ``replace``, which here returns the glob as the configuration wrote it.
#: - ``optionsOverride`` is merged last into every directory's options. Project
#:   formatters may write a report, so only the package's default one runs.
#: - Work the project's code left behind ends first, as with the binary (Bun
#:   never says so while a script waits). Then everything is written and the
#:   process ends, so the binary cannot run.
#:
#: A registry runner gets it on one line, so it holds no ``//`` comments.
_SOURCE: str = r"""
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import { format, stripVTControlCharacters } from "node:util";
const load = (file) => import(pathToFileURL(file).href);
const logMessage = (text) => console.log(stripVTControlCharacters(text));
const logError = (text) => console.error(stripVTControlCharacters(text));
const isPreload = import.meta.url.includes("data:text/javascript");
const targets = process.argv.slice(process.argv.indexOf("--help") + 1);
const findManifest = () => {
  const folders = isPreload
    ? [path.dirname(fs.realpathSync(process.argv[1]))]
    : process.env.PATH.split(path.delimiter)
      .map((bin) => path.join(bin, "../markdownlint-cli2"));
  const manifest = folders.map((folder) => path.join(folder, "package.json"))
    .find((file) => fs.existsSync(file));
  const { name } = JSON.parse(fs.readFileSync(manifest, "utf8"));
  return name === "markdownlint-cli2" ? fs.realpathSync(manifest) : undefined;
};
let manifest;
try { manifest = findManifest(); } catch { manifest = undefined; }
if (manifest && !process.argv.includes("--help")) process.exit(2);
if (manifest) {
  const added = { NODE_OPTIONS: " --import=data:", BUN_OPTIONS: " --preload=data:" };
  for (const [name, option] of Object.entries(isPreload ? added : {})) {
    const inherited = process.env[name] ?? "";
    const ours = inherited.lastIndexOf(option);
    if (ours > 0) process.env[name] = inherited.slice(0, ours);
    else if (ours === 0) delete process.env[name];
  }
  if (process.versions.bun) process.on("unhandledRejection", (error) => {
    logError(format("%O", error));
    process.exitCode = 1;
  });
  let code = 2;
  let isFinished = false;
  process.on("exit", () => {
    if (isFinished) return;
    logError("@STOPPED@");
    process.exitCode = 2;
  });
  try {
    const require = createRequire(manifest);
    const { main } = await load(require.resolve("markdownlint-cli2"));
    const config = ["jsonc", "yaml", "cjs", "mjs"]
      .map((kind) => path.resolve(`.markdownlint-cli2.${kind}`))
      .find((file) => fs.existsSync(file));
    const kind = path.extname(config ?? "").slice(1);
    const parse = async () => (
      await load(require.resolve(`markdownlint-cli2/parsers/${kind}`))
    ).default(fs.readFileSync(config, "utf8"));
    const options = !config ? {}
      : kind.endsWith("js") ? (await load(config)).default : await parse();
    const negated = (options?.globs ?? []).filter((glob) => glob.startsWith("!"))
      .map((glob) => Object.assign(new String(glob), { replace: () => glob }));
    const writeFile = () => { throw new Error("lintro refused a write in a check"); };
    code = await main({
      argv: [...targets, ...negated],
      noGlobs: true,
      optionsOverride: {
        fix: false,
        outputFormatters: [[require("markdownlint-cli2-formatter-default")]],
      },
      fs: { ...fs, promises: { ...fs.promises, writeFile } },
      logMessage,
      logError,
    });
  } catch (error) {
    logError(format("%O", error));
  }
  if (process.versions.bun) {
    await new Promise((done) => setTimeout(done, 0));
  } else {
    await new Promise((done) => process.once("beforeExit", done));
  }
  logError("@FINISHED@");
  await new Promise((done) => process.stdout.write("", done));
  await new Promise((done) => process.stderr.write("", done));
  isFinished = true;
  process.exit(code || process.exitCode);
}
""".replace("@STOPPED@", STOPPED).replace("@FINISHED@", FINISHED)


def read_only_command(command: Sequence[str]) -> tuple[list[str], dict[str, str]]:
    """Make a resolved markdownlint-cli2 command read-only.

    Args:
        command: The resolved command, as the version gate checked it.

    Returns:
        The command to append options and :func:`target` paths to, and the
        environment variables it needs.
    """
    spec = registry_fallback_spec(command)
    if spec is None:
        source = base64.b64encode(_SOURCE.encode()).decode()
        url = f"data:text/javascript;base64,{source}"
        options = {"NODE_OPTIONS": "--import", "BUN_OPTIONS": "--preload"}
        return [*command, "--help"], {
            name: f"{os.environ.get(name, '')} {option}={url}"
            for name, option in options.items()
        }
    # npx removes preloads and Bun ignores them, so a registry runner starts
    # ``node`` on the script itself. npx's shape ends in the binary's name;
    # bunx's names only the spec, and bunx provides Bun as ``node`` on a machine
    # without Node.js.
    runner = command[:-1] if command[0] == "npx" else [command[0], "--package", spec]
    script = " ".join(_SOURCE.split())
    arguments = ["--input-type=module", "--eval", script, "lintro", "--help"]
    return [*runner, shutil.which("node") or "node", *arguments], {}


def target(path: str) -> str:
    """Name one file for markdownlint-cli2.

    It applies all of a project's exclusions to glob patterns, but only some to
    its literal ``:path`` form, so that is used only for a name that could be
    read as a pattern.

    Args:
        path: Path relative to the working directory.

    Returns:
        The argument that selects exactly this file.
    """
    return path if re.fullmatch(r"[\w./ -]+", path) else f":{path}"
