"""Entry point for the Lintro CLI."""

import sys

from lintro.utils.fd_exec import LAUNCH_ARG
from lintro.utils.fd_exec import main as fd_exec

if __name__ == "__main__":
    # A compiled binary started as the Trivy launcher (#423) runs nothing
    # else, so it is checked before the CLI is imported.
    if len(sys.argv) > 1 and sys.argv[1] == LAUNCH_ARG:
        fd_exec(sys.argv[1:])

    from lintro.cli import main

    main()
