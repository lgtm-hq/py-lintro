"""Output captured from real ``astro check`` runs (#3630).

Captured with the pinned astro under Node, ``ASTRO_TELEMETRY_DISABLED=1`` and
stdin closed, stdout and stderr combined in the order astro wrote them. The
project had an ``astro.config.mjs`` and one ``.astro`` page.
"""

from __future__ import annotations

#: ``CI=1``, project without ``@astrojs/check`` and ``typescript``: exit 1.
MISSING_PACKAGES_CI: str = (
    "To continue, Astro requires the following dependency to be installed: "
    "\x1b[1m@astrojs/check\x1b[22m. Packages cannot be installed automatically "
    "in CI environments.\n"
    "To continue, Astro requires the following dependency to be installed: "
    "\x1b[1mtypescript\x1b[22m. Packages cannot be installed automatically "
    "in CI environments.\n"
    "\x1b[31m\x1b[1m07:01:16\x1b[22m [ERROR] [check]\x1b[39m The "
    "`@astrojs/check` and `typescript` packages are required for this command "
    "to work. Please manually install them into your project and try again.\n"
)

#: ``CI`` unset, same project: astro prints its install prompt, reads EOF from
#: the closed stdin and exits 0 having checked nothing.
INSTALL_PROMPT_NO_CI: str = (
    "To continue, Astro requires the following dependency to be installed: "
    "@astrojs/check.\n\n"
    "  Astro will run the following command:\n"
    "  If you skip this step, you can always run it yourself later\n"
    "╭────────────────────────────────────╮\n"
    "│  npm i @astrojs/check typescript   │\n"
    "╰────────────────────────────────────╯\n"
    "\x1b[?25l◆  Continue?\n● Yes / ○ No\n\n"
)

#: ``CI=1``, packages installed, no findings: exit 0.
CLEAN_RUN: str = (
    "\x1b[2m07:01:17\x1b[22m \x1b[34m[types]\x1b[39m Generated \x1b[2m42ms\x1b[22m\n"
    "\x1b[2m07:01:17\x1b[22m \x1b[34m[check]\x1b[39m Getting diagnostics for "
    "Astro files in /private/tmp/astro3630/proj2...\n"
    "Result (3 files): \n- 0 errors\n- 0 warnings\n- 0 hints\n\n"
)
