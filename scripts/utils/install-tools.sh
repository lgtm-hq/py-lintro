#!/usr/bin/env bash
set -euo pipefail

# install-tools.sh - Simplified tool installer for lintro
#
# This script installs all external tools required by lintro.
# It uses consistent installation methods and is optimized for Docker environments.
#
# Usage:
#   ./scripts/install-tools.sh [--help] [--dry-run] [--verbose] [--local|--docker]
#                              [--tools tool1,tool2,...] [--replace]
#
# Exit status (lintro install relies on it, #3567):
#   0   every requested tool is installed and, after a --tools run, accepted
#       by lintro's post-install version check
#   42  the install ran, but the version found on PATH is refused: below the
#       minimum, on the known-bad list, or (under --replace) not the pin or
#       unreadable; lintro install reports this as REFUSED
#   1   anything else failed: usage, download, checksum, or a version check
#       that could not run under --replace (lintro install reports FAILED)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
# SC1091: path is dynamically constructed, file exists at runtime
# shellcheck source=utils.sh disable=SC1091
source "$SCRIPT_DIR/utils.sh"

# Get tool version from lintro/_tool_versions.py
# This module is the single source of truth for all tool versions
# Uses runpy.run_path() to execute the file directly without package installation
# Note: TOOL_VERSIONS uses ToolName enum keys; get_tool_version handles aliases
get_tool_version() {
	local tool_name="$1"
	local version
	version=$(python3 -c "
import runpy
import sys

sys.path.insert(0, '$PROJECT_ROOT')
mod = runpy.run_path('$PROJECT_ROOT/lintro/_tool_versions.py')
# Use get_tool_version which handles ToolName keys and package aliases
version = mod['get_tool_version']('$tool_name')
if version:
    print(version)
else:
    sys.exit(1)
" 2>/dev/null)
	if [ -z "$version" ]; then
		echo "ERROR: Version for '$tool_name' not found in lintro/_tool_versions.py" >&2
		return 1
	fi
	echo "$version"
}

# Get a tool's minimum *compatible* version (manifest ``min_version``), which is
# the floor lintro enforces at runtime. Distro-packaged tools install whatever
# the package manager ships, so the install path compares against this rather
# than the recommended pin.
get_tool_min_version() {
	local tool_name="$1"
	local version
	version=$(python3 -c "
import runpy
import sys

sys.path.insert(0, '$PROJECT_ROOT')
mod = runpy.run_path('$PROJECT_ROOT/lintro/_tool_versions.py')
print(mod['get_min_version'](mod['ToolName']('$tool_name')))
" 2>/dev/null)
	if [ -z "$version" ]; then
		echo "ERROR: Minimum version for '$tool_name' not found" >&2
		return 1
	fi
	echo "$version"
}

# Print the companion npm packages a tool installs with (install.companions in
# lintro/tools/manifest.src.json, the list `lintro install` also reads) as
# space-separated "package@version" specs, versions from _tool_versions.py.
# Prints nothing for a tool without companions (#3621).
get_companion_specs() {
	local tool_name="$1"
	python3 -c '
import json
import runpy
import sys

root, name = sys.argv[1], sys.argv[2]
sys.path.insert(0, root)
mod = runpy.run_path(f"{root}/lintro/_tool_versions.py")
with open(f"{root}/lintro/tools/manifest.src.json", encoding="utf-8") as fh:
    tools = json.load(fh)["tools"]
entry = next(tool for tool in tools if tool["name"] == name)
specs = []
for package in entry.get("install", {}).get("companions", []):
    version = mod["get_tool_version"](package)
    if not version:
        sys.exit(f"ERROR: Version for companion {package!r} not found")
    specs.append(f"{package}@{version}")
print(" ".join(specs))
' "$PROJECT_ROOT" "$tool_name"
}

# Show help if requested
if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
	cat <<'EOF'
Usage: install-tools.sh [--help] [--dry-run] [--verbose] [--local|--docker]
                       [--tools tool1,tool2,...] [--replace]

Tool Installation Script
Installs all required linting and formatting tools.

Options:
  --help, -h     Show this help message
  --dry-run      Show what would be done without executing
  --verbose      Enable verbose output
  --local        Install tools locally (default)
  --docker       Install tools system-wide for Docker
  --tools LIST   Only install the specified tools (comma-separated)
  --replace      Install the pinned release even when the tool is already on
                 PATH, replacing whatever version is there (requires --tools;
                 lintro install uses it for a known-bad release). Without it,
                 a tool already on PATH is kept.

After a --tools run, each tool found on PATH is checked against lintro's
minimum version and known-bad list; a refused version exits non-zero.

This script installs:
  - Ruff (Python linter and formatter)
  - Pydoclint (docstring linter)
  - Black (Python formatter; runs as a post-check in Lintro)
  - Prettier (code formatter)
  - Markdownlint-cli2 (Markdown linter)
  - Yamllint (YAML linter)
  - Hadolint (Dockerfile linter)
  - Import-linter (Python import-contract checker)
  - Pylint (Python static analyser; duplicate-code)
  - Actionlint (GitHub Actions workflow linter)
  - Bandit (Python security linter)
  - Mypy (Python static type checker)
  - Cppcheck (C/C++ static analysis)
  - Checkov (Terraform Infrastructure-as-Code security scanner)
  - Clippy (Rust linter; requires Rust toolchain)
  - Rustfmt (Rust formatter; requires Rust toolchain)
  - Cargo-audit (Rust dependency vulnerability scanner; requires Rust toolchain)
  - Cargo-deny (Rust dependency license/advisory checker; requires Rust toolchain)
  - OSV-Scanner (Multi-ecosystem vulnerability scanner)
  - Trivy (Vulnerability, misconfiguration, secret and license scanner; binary only, no DB)
  - Oxlint (JavaScript/TypeScript linter)
  - Oxfmt (JavaScript/TypeScript formatter)
  - Semgrep (Security scanner)
  - ShellCheck (Shell script linter)
  - shfmt (Shell script formatter)
  - Spectral (OpenAPI/AsyncAPI/JSON Schema linter)
  - dotenv-linter (.env file linter and fixer)
  - SQLFluff (SQL linter and formatter)
  - Taplo (TOML linter and formatter)
  - Vale (Prose/documentation linter)
  - TypeScript (TypeScript compiler and type checker)
  - Astro Check (Astro component type checker)
  - Gitleaks (Secret detection scanner)
  - Svelte Check (Svelte component type checker)
  - tsc (TypeScript type checker)
  - Vue-tsc (Vue TypeScript type checker)

Use this script to set up a complete development environment.
EOF
	exit 0
fi

# Global flags
DRY_RUN=0
# Note: VERBOSE may already be set by utils.sh, so use default
VERBOSE="${VERBOSE:-0}"
TOOL_FILTER=""
# --replace: install the pinned release over a tool already on PATH (#3567).
REPLACE=0
# Exit status for a refused version; see the header. lintro's check module
# exits with the same status.
EXIT_REFUSED=42

# Parse flags and collect positional args
POSITIONAL=()
while [[ $# -gt 0 ]]; do
	case "$1" in
	--dry-run)
		DRY_RUN=1
		shift
		;;
	--verbose)
		VERBOSE=1
		shift
		;;
	--replace)
		REPLACE=1
		shift
		;;
	--tools)
		if [[ -z "${2:-}" || "$2" == --* ]]; then
			echo "Error: --tools requires a non-empty comma-separated list of tool names" >&2
			exit 1
		fi
		TOOL_FILTER="$2"
		shift 2
		;;
	--tools=*)
		TOOL_FILTER="${1#*=}"
		if [[ -z "$TOOL_FILTER" ]]; then
			echo "Error: --tools requires a non-empty comma-separated list of tool names" >&2
			exit 1
		fi
		shift
		;;
	--help | -h)
		# Already handled above
		shift
		;;
	*)
		POSITIONAL+=("$1")
		shift
		;;
	esac
done
set -- "${POSITIONAL[@]:-}"

# Tool filter: when --tools is set, only install the listed tools.
# Accepts comma-separated names matching the install block identifiers
# (e.g., osv-scanner, hadolint, ruff). Normalizes underscores to hyphens.
should_install() {
	local tool_name="$1"
	# No filter = install everything
	[[ -z "$TOOL_FILTER" ]] && return 0
	# Normalize: replace underscores with hyphens for matching
	local normalized_filter="${TOOL_FILTER//_/-}"
	local normalized_name="${tool_name//_/-}"
	# Check if tool is in the comma-separated list
	IFS=',' read -ra filter_list <<<"$normalized_filter"
	for item in "${filter_list[@]}"; do
		# Trim whitespace
		item="${item## }"
		item="${item%% }"
		[[ "$item" == "$normalized_name" ]] && return 0
	done
	return 1
}

# Supported tool names for --tools validation.
# Kept in sync with the should_install blocks and tools_to_verify array.
# Note: a few tools are filtered under one name and verified under another.
# markdownlint lists both names here, so --tools markdownlint-cli2 is valid.
# import-linter lists only the filter name, so --tools lint-imports is
# rejected by the validation below; the verification loop reconnects
# import-linter to lint-imports with an explicit alias branch.
SUPPORTED_TOOLS=(
	"actionlint" "astro" "bandit" "black" "buf" "cargo-audit" "cargo-deny"
	"checkov" "clippy" "commitlint" "cppcheck" "dotenv-linter" "gitleaks" "golangci-lint" "hadolint" "html-validate" "import-linter" "markdownlint" "markdownlint-cli2" "mypy" "osv-scanner"
	"oxfmt" "oxlint" "pip-audit" "prettier" "pydoclint" "pylint" "ruff" "rustfmt" "semgrep"
	"shellcheck" "shfmt" "spectral" "sqlfluff" "stylelint" "svelte-check" "taplo"
	"trivy" "trufflehog" "tsc" "typos"
	"vale" "vue-tsc" "yamllint"
)

# Validate --tools filter against known tool names (fail-fast on typos).
if [[ -n "$TOOL_FILTER" ]]; then
	IFS=',' read -ra _filter_entries <<<"${TOOL_FILTER//_/-}"
	_invalid=()
	for _entry in "${_filter_entries[@]}"; do
		_entry="${_entry## }"
		_entry="${_entry%% }"
		_found=false
		for _supported in "${SUPPORTED_TOOLS[@]}"; do
			[[ "$_entry" == "$_supported" ]] && {
				_found=true
				break
			}
		done
		[[ "$_found" == false ]] && _invalid+=("$_entry")
	done
	if [[ ${#_invalid[@]} -gt 0 ]]; then
		echo "Error: unknown tool(s) in --tools: ${_invalid[*]}" >&2
		echo "Supported tools: ${SUPPORTED_TOOLS[*]}" >&2
		exit 1
	fi
	unset _filter_entries _invalid _entry _found _supported
fi

# Tools whose install path downloads (or uv-installs) exactly the pinned
# release, so --replace can put that release in place of an existing one.
# cppcheck comes from brew/apt, which install whatever version they ship.
REPLACEABLE_TOOLS=(
	"actionlint" "buf" "checkov" "dotenv-linter" "gitleaks" "golangci-lint"
	"hadolint" "osv-scanner" "shellcheck" "shfmt" "taplo" "trivy" "trufflehog" "vale"
)

if [[ $REPLACE -eq 1 ]]; then
	if [[ -z "$TOOL_FILTER" ]]; then
		echo "Error: --replace requires --tools; name the tools to replace" >&2
		exit 1
	fi
	IFS=',' read -ra _filter_entries <<<"${TOOL_FILTER//_/-}"
	for _entry in "${_filter_entries[@]}"; do
		_entry="${_entry## }"
		_entry="${_entry%% }"
		_found=false
		for _replaceable in "${REPLACEABLE_TOOLS[@]}"; do
			[[ "$_entry" == "$_replaceable" ]] && {
				_found=true
				break
			}
		done
		if [[ "$_found" == false ]]; then
			echo "Error: --replace cannot install a pinned release of $_entry: this script gets it from a package manager that does not pin versions. Install the version lintro pins by hand." >&2
			exit 1
		fi
	done
	unset _filter_entries _entry _found _replaceable
fi

# Whether a tool already on PATH may stand in for the pinned install.
# Under --replace it never does: the caller asked for the pinned release.
keep_installed() {
	[[ $REPLACE -eq 0 ]] && command -v "$1" &>/dev/null
}

# Check each named tool found on PATH the way `lintro check` does: a version
# below the manifest minimum or on the tool's known-bad list is refused, and
# the run exits $EXIT_REFUSED (#3567). Under --replace (the module's --strict)
# a version that cannot be read, or any version other than the pin, is
# refused too. The check runs lintro's own module, under LINTRO_PYTHON when
# lintro passes the Python it runs with. The module exits $EXIT_REFUSED for a
# refusal; any other failure means the check could not run (no Python that
# imports lintro, no generated manifest). Under --replace that fails the run
# (exit 1); otherwise it is skipped with a warning.
check_installed_versions() {
	[[ $# -eq 0 ]] && return 0
	if [ "$DRY_RUN" -eq 1 ]; then
		log_info "[DRY-RUN] Would check $* against lintro's minimum versions and known-bad list"
		return 0
	fi
	local python="${LINTRO_PYTHON:-python3}"
	local strict=()
	local check_path="$PATH"
	if [[ $REPLACE -eq 1 ]]; then
		strict=(--strict)
		check_path="${CALLER_PATH:-$PATH}"
	fi
	echo -e "${YELLOW}Checking versions against lintro's minimum and known-bad list...${NC}"
	local rc=0
	PATH="$check_path" \
		PYTHONPATH="$PROJECT_ROOT${PYTHONPATH:+:$PYTHONPATH}" \
		"$python" -m lintro.tools.core.installed_version_check \
		${strict[@]+"${strict[@]}"} "$@" || rc=$?
	case "$rc" in
	0)
		echo -e "${GREEN}✓ Versions accepted${NC}"
		;;
	"$EXIT_REFUSED")
		echo -e "${RED}✗ lintro refuses the version found on PATH.${NC}" >&2
		echo -e "${RED}  This run installs into $BIN_DIR. If another install comes first on PATH, remove it or put $BIN_DIR first.${NC}" >&2
		exit "$EXIT_REFUSED"
		;;
	*)
		if [[ $REPLACE -eq 1 ]]; then
			echo -e "${RED}✗ Cannot check the replaced version: $python could not run lintro's version check (exit $rc). Run lintro install instead, or set LINTRO_PYTHON to the Python lintro runs with.${NC}" >&2
			exit 1
		fi
		echo -e "${YELLOW}⚠ Skipped the version check: $python could not run lintro's version check (exit $rc)${NC}"
		;;
	esac
}

# Script-specific logging (prefixed)
install_log() { echo "[install-tools] $*"; }

# Helper function to ensure bun is installed
# Returns 0 on success, non-zero on failure (does not call exit)
ensure_bun_installed() {
	if command -v bun &>/dev/null; then
		return 0
	fi

	echo -e "${YELLOW}bun not found, trying to install...${NC}"

	if [ $DRY_RUN -eq 1 ]; then
		log_info "[DRY-RUN] Would install bun via curl"
		return 0
	fi

	# Install bun via official installer (works on Linux and macOS)
	# Justification: Official bun installer from trusted source (bun.sh)
	# nosemgrep: curl-pipe-bash
	if curl -fsSL https://bun.sh/install | bash; then
		# Source bun environment (respect existing BUN_INSTALL if set)
		if [ -z "${BUN_INSTALL:-}" ] && [ -f "$HOME/.bun/bin/bun" ]; then
			export BUN_INSTALL="$HOME/.bun"
		fi
		export PATH="${BUN_INSTALL:-$HOME/.bun}/bin:$PATH"
		return 0
	fi

	# Try Homebrew on macOS as fallback
	if command -v brew &>/dev/null; then
		echo -e "${YELLOW}Trying Homebrew for bun...${NC}"
		if brew install oven-sh/bun/bun; then
			return 0
		fi
	fi

	echo -e "${RED}✗ Cannot install bun automatically. Please install bun manually: https://bun.sh${NC}"
	return 1
}

# Simple downloader with retries/backoff
download_with_retries() {
	local url="$1"
	shift
	local out="$1"
	shift
	local attempts=${1:-3}
	local delay=0.5
	local i
	for ((i = 1; i <= attempts; i++)); do
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would download $url to $out"
			return 0
		fi
		if curl -fsSL "$url" -o "$out"; then
			return 0
		fi
		sleep "$delay"
		delay=$(awk -v d="$delay" 'BEGIN{ printf "%.2f", d*2 }')
	done
	return 1
}

# Default to local installation
INSTALL_MODE="${1:-local}"
log_verbose "Selected mode: $INSTALL_MODE"

echo -e "${BLUE}=== Lintro Tool Installer ===${NC}"
echo -e "Mode: ${INSTALL_MODE}"
echo ""

# Determine installation paths based on mode
if [ "$INSTALL_MODE" = "--docker" ] || [ "$INSTALL_MODE" = "docker" ]; then
	BIN_DIR="/usr/local/bin"
	echo -e "${YELLOW}Installing tools system-wide for Docker environment${NC}"
else
	# Local installation - use ~/.local/bin
	BIN_DIR="$HOME/.local/bin"
	mkdir -p "$BIN_DIR"
	echo -e "${YELLOW}Installing tools locally to $BIN_DIR${NC}"
	echo -e "${YELLOW}Make sure $BIN_DIR is in your PATH:${NC}"
	echo -e "${YELLOW}    export PATH=\"\$HOME/.local/bin:\$PATH\"${NC}"
fi

# Tools installed into $BIN_DIR must be reachable for the rest of this run:
# later install steps probe with `command -v`, and so does the verification
# loop. Without this a freshly installed binary would be reported missing (and
# reinstalled) purely because the caller's shell has not been reloaded. This
# only affects this process; the reminder above still applies to the user's
# own shell.
# Preserve the caller's PATH so --replace checks the executable the caller will
# actually resolve rather than one only reachable via the temporary BIN_DIR
# prepend below.
CALLER_PATH="$PATH"
case ":$PATH:" in
*":$BIN_DIR:"*) ;;
*) export PATH="$BIN_DIR:$PATH" ;;
esac

# Function to detect platform and architecture
detect_platform() {
	local os
	local arch
	os=$(uname -s)
	arch=$(uname -m)

	# Normalize OS names
	case "$os" in
	Darwin) os="Darwin" ;;
	Linux) os="Linux" ;;
	MINGW* | MSYS* | CYGWIN*) os="Windows" ;;
	*) ;; # keep original value
	esac

	# Normalize architecture names
	case "$arch" in
	x86_64) arch="x86_64" ;;
	amd64) arch="x86_64" ;;
	aarch64) arch="arm64" ;;
	arm64) arch="arm64" ;;
	*) ;; # keep original value
	esac

	echo "${os}-${arch}"
}

# Function to install Python package with fallbacks (uv pip preferred)
install_python_package() {
	local package="$1"
	local version="${2:-}"
	local full_package="$package"

	if ! should_install "$package"; then
		log_verbose "Skipping $package (not in --tools filter)"
		return 0
	fi

	if [ -n "$version" ]; then
		full_package="$package==$version"
	fi

	# Prefer uv pip when available. Do not use `uv run` to locate the
	# binary: `uv run` syncs this repo's pyproject.toml ranges
	# (ruff>=0.15.9 → latest) and would copy the floated pin into
	# BIN_DIR (#2220).
	if command -v uv &>/dev/null; then
		if uv pip install "$full_package"; then
			local installed_path
			installed_path=$(command -v "$package" 2>/dev/null || true)
			if [ -n "$installed_path" ] && [ -f "$installed_path" ] &&
				[ "$installed_path" != "$BIN_DIR/$package" ]; then
				cp "$installed_path" "$BIN_DIR/$package"
				chmod +x "$BIN_DIR/$package"
				echo -e "${YELLOW}Copied $package to $BIN_DIR${NC}"
			fi
			return 0
		fi
	fi

	# Fallback to pip
	if command -v pip &>/dev/null; then
		if pip install "$full_package"; then
			return 0
		fi
	fi

	# Try system package managers as last resort
	if command -v brew &>/dev/null; then
		if brew install "$package"; then
			return 0
		fi
	fi

	return 1
}

# Verify a downloaded file against a release checksums file.
#
# Usage: verify_sha256 <file> <sums-file> <asset-name>
#
# The sums file holds ``<sha256>  <asset>`` or ``<sha256> *<asset>`` lines
# (sha256sum text and binary mode). Fails closed: a missing or empty sums
# file, no line for the asset, no hash tool, or a mismatch each print a
# reason and return 1. Nothing is ever skipped.
verify_sha256() {
	local file="$1"
	local sums="$2"
	local asset="$3"
	local expected
	local actual

	if [ ! -s "$sums" ]; then
		echo -e "${RED}✗ Checksum file for $asset is missing or empty${NC}"
		return 1
	fi
	expected=$(awk -v asset="$asset" '{
		name = $2
		sub(/^\*/, "", name)
		if (name == asset) { print $1; exit }
	}' "$sums")
	if [ -z "$expected" ]; then
		echo -e "${RED}✗ No checksum entry for $asset in $(basename "$sums")${NC}"
		return 1
	fi
	if command -v sha256sum >/dev/null 2>&1; then
		actual=$(sha256sum "$file" | awk '{print $1}')
	elif command -v shasum >/dev/null 2>&1; then
		actual=$(shasum -a 256 "$file" | awk '{print $1}')
	else
		echo -e "${RED}✗ Unable to verify $asset: no hash tool found (sha256sum or shasum required)${NC}"
		return 1
	fi
	if [ "$expected" != "$actual" ]; then
		echo -e "${RED}✗ Checksum mismatch for $asset (expected $expected, got $actual)${NC}"
		return 1
	fi
	echo -e "${GREEN}✓ Checksum verified for $asset${NC}"
}

# Map detect_platform output to the asset name hadolint publishes.
#
# hadolint releases ship hadolint-{linux,macos}-{x86_64,arm64} (plus a
# Windows .exe this script does not handle). Prints nothing and returns 1
# when the platform has no published asset.
hadolint_asset_name() {
	local platform="$1"
	local os="${platform%%-*}"
	local arch="${platform#*-}"
	case "$os" in
	Linux) os="linux" ;;
	Darwin) os="macos" ;;
	*) return 1 ;;
	esac
	case "$arch" in
	x86_64 | arm64) ;;
	*) return 1 ;;
	esac
	echo "hadolint-${os}-${arch}"
}

# Homebrew fallback for a platform hadolint publishes no asset for.
#
# Only --local may use it: brew installs whatever version it ships, without
# the release checksum, so the tools image must never take this path.
install_hadolint_via_brew() {
	local platform="$1"
	local target_path="$2"

	if [ "$INSTALL_MODE" = "--docker" ] || [ "$INSTALL_MODE" = "docker" ]; then
		echo -e "${RED}✗ hadolint publishes no release asset for $platform; --docker does not fall back to Homebrew${NC}"
		exit 1
	fi
	if [ "$REPLACE" -eq 1 ]; then
		echo -e "${RED}✗ hadolint publishes no release asset for $platform; --replace does not fall back to Homebrew, which cannot install the pinned release${NC}" >&2
		exit 1
	fi
	if ! command -v brew &>/dev/null; then
		echo -e "${RED}✗ hadolint publishes no release asset for $platform and Homebrew is unavailable${NC}"
		exit 1
	fi
	echo -e "${YELLOW}⚠ hadolint publishes no release asset for $platform; falling back to Homebrew (unpinned, not checksum-verified)${NC}"
	if [ $DRY_RUN -eq 1 ]; then
		log_info "[DRY-RUN] Would run brew install hadolint"
		return 0
	fi
	if brew install hadolint; then
		local brew_path
		brew_path="$(brew --prefix hadolint)/bin/hadolint"
		if [ -f "$brew_path" ]; then
			cp "$brew_path" "$target_path"
			chmod +x "$target_path"
			echo -e "${GREEN}✓ hadolint installed via Homebrew${NC}"
			return 0
		fi
	fi
	echo -e "${RED}✗ Homebrew failed to install hadolint${NC}"
	exit 1
}

# Install hadolint from its GitHub release, verified against the release's
# checksums.sha256. Any download or verification failure exits non-zero.
install_hadolint() {
	local version="$1"
	local target_path="$BIN_DIR/hadolint"

	if ! should_install "hadolint"; then
		log_verbose "Skipping hadolint (not in --tools filter)"
		return 0
	fi

	echo -e "${BLUE}Installing hadolint...${NC}"

	local platform
	platform=$(detect_platform)
	echo -e "${YELLOW}Detected platform: $platform${NC}"

	local asset
	if ! asset=$(hadolint_asset_name "$platform"); then
		install_hadolint_via_brew "$platform" "$target_path"
		return 0
	fi

	local release_url="https://github.com/hadolint/hadolint/releases/download/v${version}"
	echo -e "${YELLOW}Download URL: $release_url/$asset${NC}"
	if [ $DRY_RUN -eq 1 ]; then
		log_info "[DRY-RUN] Would install $asset v${version} verified against checksums.sha256"
		return 0
	fi

	local workdir
	workdir=$(mktemp -d)
	if ! download_with_retries "$release_url/$asset" "$workdir/$asset" 3; then
		rm -rf "$workdir"
		echo -e "${RED}✗ Failed to download $release_url/$asset${NC}"
		exit 1
	fi
	if ! download_with_retries "$release_url/checksums.sha256" "$workdir/checksums.sha256" 3; then
		rm -rf "$workdir"
		echo -e "${RED}✗ Failed to download $release_url/checksums.sha256; refusing to install an unverified hadolint${NC}"
		exit 1
	fi
	if ! verify_sha256 "$workdir/$asset" "$workdir/checksums.sha256" "$asset"; then
		rm -rf "$workdir"
		exit 1
	fi
	cp "$workdir/$asset" "$target_path"
	chmod +x "$target_path"
	rm -rf "$workdir"
	echo -e "${GREEN}✓ hadolint v${version} installed successfully${NC}"
}

# Function to install system dependencies for Docker
install_system_deps() {
	if [ "$INSTALL_MODE" = "--docker" ] || [ "$INSTALL_MODE" = "docker" ]; then
		echo -e "${BLUE}Installing system dependencies...${NC}"

		# Update package lists
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would run apt-get update and install system packages"
			return
		fi
		apt-get update

		# Install essential packages
		apt-get install -y --no-install-recommends \
			curl \
			ca-certificates \
			git \
			gnupg

		# Note: bun will be installed via ensure_bun_installed() when needed

		# Install Python packages via apt (more reliable in Docker)
		apt-get install -y --no-install-recommends \
			python3-pip \
			python3-venv

		# Clean up
		apt-get clean
		rm -rf /var/lib/apt/lists/*

		echo -e "${GREEN}✓ System dependencies installed${NC}"
	fi
}

# Ensure cargo-audit build deps are available in local Linux environments
ensure_cargo_audit_deps() {
	if [ "$INSTALL_MODE" = "--docker" ] || [ "$INSTALL_MODE" = "docker" ]; then
		return
	fi
	if ! command -v apt-get &>/dev/null; then
		return
	fi

	# Check which packages are missing
	local missing_pkgs=()
	if ! dpkg-query -W -f='${Status}' libssl-dev 2>/dev/null | grep "install ok installed" >/dev/null; then
		missing_pkgs+=("libssl-dev")
	fi
	if ! command -v pkg-config &>/dev/null && ! dpkg-query -W -f='${Status}' pkg-config 2>/dev/null | grep "install ok installed" >/dev/null; then
		missing_pkgs+=("pkg-config")
	fi

	if [ ${#missing_pkgs[@]} -eq 0 ]; then
		log_verbose "cargo-audit deps (libssl-dev, pkg-config) already installed"
		return
	fi

	local apt_cmd="apt-get"
	if [ "$(id -u)" -ne 0 ]; then
		if command -v sudo &>/dev/null; then
			apt_cmd="sudo apt-get"
		else
			echo -e "${YELLOW}⚠ cargo-audit deps need apt-get but sudo is unavailable${NC}"
			return
		fi
	fi

	if [ $DRY_RUN -eq 1 ]; then
		log_info "[DRY-RUN] Would install ${missing_pkgs[*]} for cargo-audit"
		return
	fi

	echo -e "${BLUE}Installing missing cargo-audit deps: ${missing_pkgs[*]}${NC}"
	$apt_cmd update
	$apt_cmd install -y --no-install-recommends "${missing_pkgs[@]}"
}

# Main installation process
main() {
	echo -e "${YELLOW}Starting tool installation...${NC}"
	echo ""

	# Install system dependencies if in Docker mode
	if [ "$INSTALL_MODE" = "--docker" ] || [ "$INSTALL_MODE" = "docker" ]; then
		install_system_deps
	fi

	# Install hadolint (Docker linting)
	# Release binary, verified against the release's checksums.sha256
	HADOLINT_VERSION=$(get_tool_version "hadolint") || exit 1
	install_hadolint "$HADOLINT_VERSION"

	# Install gitleaks (secret detection)
	if should_install "gitleaks"; then
		echo -e "${BLUE}Installing gitleaks...${NC}"
		GITLEAKS_VERSION=$(get_tool_version "gitleaks") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install gitleaks v${GITLEAKS_VERSION}"
		elif keep_installed gitleaks; then
			echo -e "${GREEN}✓ gitleaks already installed${NC}"
		else
			tmpdir=$(mktemp -d)
			os=$(uname -s | tr '[:upper:]' '[:lower:]')
			arch=$(uname -m)
			case "$arch" in
			x86_64 | amd64) arch_name="x64" ;;
			aarch64 | arm64) arch_name="arm64" ;;
			*) echo -e "${RED}✗ Unsupported architecture: $arch${NC}" && exit 1 ;;
			esac
			tgz_url="https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_${os}_${arch_name}.tar.gz"
			checksum_url="https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_checksums.txt"
			if download_with_retries "$tgz_url" "$tmpdir/gitleaks.tar.gz" 3; then
				# Require checksum verification before installing
				if ! download_with_retries "$checksum_url" "$tmpdir/checksums.txt" 3; then
					echo -e "${RED}✗ Failed to download checksum file for gitleaks${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				echo -e "${BLUE}Verifying checksum for gitleaks...${NC}"
				expected=$(grep "gitleaks_${GITLEAKS_VERSION}_${os}_${arch_name}.tar.gz" "$tmpdir/checksums.txt" | awk '{print $1}')
				if [ -z "$expected" ]; then
					echo -e "${RED}✗ Checksum entry not found for gitleaks_${GITLEAKS_VERSION}_${os}_${arch_name}.tar.gz in ${tmpdir}/checksums.txt${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				if command -v sha256sum >/dev/null 2>&1; then
					actual=$(sha256sum "$tmpdir/gitleaks.tar.gz" | awk '{print $1}')
				elif command -v shasum >/dev/null 2>&1; then
					actual=$(shasum -a 256 "$tmpdir/gitleaks.tar.gz" | awk '{print $1}')
				else
					echo -e "${RED}✗ Unable to compute checksum: no hash tool found (sha256sum or shasum required)${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				if [ "$expected" != "$actual" ]; then
					echo -e "${RED}✗ Checksum mismatch for gitleaks (expected: $expected, got: $actual)${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				echo -e "${GREEN}✓ Checksum verified${NC}"
				tar -xzf "$tmpdir/gitleaks.tar.gz" -C "$tmpdir"
				cp "$tmpdir/gitleaks" "$BIN_DIR/gitleaks"
				chmod +x "$BIN_DIR/gitleaks"
				echo -e "${GREEN}✓ gitleaks installed successfully${NC}"
			else
				echo -e "${RED}✗ Failed to download gitleaks${NC}"
				rm -rf "$tmpdir"
				exit 1
			fi
			rm -rf "$tmpdir"
		fi
	fi # gitleaks

	# Install golangci-lint (Go meta-linter).
	# Note: golangci-lint requires the Go toolchain to be present to analyze a
	# module; this block installs only the golangci-lint binary.
	if should_install "golangci-lint"; then
		echo -e "${BLUE}Installing golangci-lint...${NC}"
		GOLANGCI_LINT_VERSION=$(get_tool_version "golangci_lint") || exit 1

		# Download, verify, and install the pinned golangci-lint binary.
		install_golangci_lint_binary() {
			local tmpdir os arch arch_name asset base_url tgz_url checksum_url
			local expected actual
			tmpdir=$(mktemp -d)
			os=$(uname -s | tr '[:upper:]' '[:lower:]')
			arch=$(uname -m)
			case "$arch" in
			x86_64 | amd64) arch_name="amd64" ;;
			aarch64 | arm64) arch_name="arm64" ;;
			*) echo -e "${RED}✗ Unsupported architecture: $arch${NC}" && exit 1 ;;
			esac
			asset="golangci-lint-${GOLANGCI_LINT_VERSION}-${os}-${arch_name}"
			base_url="https://github.com/golangci/golangci-lint/releases/download/v${GOLANGCI_LINT_VERSION}"
			tgz_url="${base_url}/${asset}.tar.gz"
			checksum_url="${base_url}/golangci-lint-${GOLANGCI_LINT_VERSION}-checksums.txt"
			if ! download_with_retries "$tgz_url" "$tmpdir/golangci-lint.tar.gz" 3; then
				echo -e "${RED}✗ Failed to download golangci-lint${NC}"
				rm -rf "$tmpdir"
				return 1
			fi
			# Require checksum verification before installing
			if ! download_with_retries "$checksum_url" "$tmpdir/checksums.txt" 3; then
				echo -e "${RED}✗ Failed to download checksum file for golangci-lint${NC}"
				rm -rf "$tmpdir"
				exit 1
			fi
			echo -e "${BLUE}Verifying checksum for golangci-lint...${NC}"
			# Exact filename match — avoid also matching *.tar.gz.sbom.json.
			expected=$(awk -v f="${asset}.tar.gz" '$2 == f { print $1; exit }' "$tmpdir/checksums.txt")
			if [ -z "$expected" ]; then
				echo -e "${RED}✗ Checksum entry not found for ${asset}.tar.gz${NC}"
				rm -rf "$tmpdir"
				exit 1
			fi
			if command -v sha256sum >/dev/null 2>&1; then
				actual=$(sha256sum "$tmpdir/golangci-lint.tar.gz" | awk '{print $1}')
			elif command -v shasum >/dev/null 2>&1; then
				actual=$(shasum -a 256 "$tmpdir/golangci-lint.tar.gz" | awk '{print $1}')
			else
				echo -e "${RED}✗ Unable to compute checksum: no hash tool found (sha256sum or shasum required)${NC}"
				rm -rf "$tmpdir"
				exit 1
			fi
			if [ "$expected" != "$actual" ]; then
				echo -e "${RED}✗ Checksum mismatch for golangci-lint (expected: $expected, got: $actual)${NC}"
				rm -rf "$tmpdir"
				exit 1
			fi
			echo -e "${GREEN}✓ Checksum verified${NC}"
			tar -xzf "$tmpdir/golangci-lint.tar.gz" -C "$tmpdir"
			cp "$tmpdir/${asset}/golangci-lint" "$BIN_DIR/golangci-lint"
			chmod +x "$BIN_DIR/golangci-lint"
			rm -rf "$tmpdir"
			return 0
		}

		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install golangci-lint v${GOLANGCI_LINT_VERSION}"
		elif keep_installed golangci-lint; then
			# Honor the pinned version: a stale binary (notably a v1 binary that
			# cannot parse the v2 config this plugin targets) must be upgraded
			# rather than silently accepted.
			installed_version=$(golangci-lint version 2>/dev/null |
				grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1)
			if [ -n "$installed_version" ] && version_ge "$installed_version" "$GOLANGCI_LINT_VERSION"; then
				echo -e "${GREEN}✓ golangci-lint v${installed_version} already installed (>= v${GOLANGCI_LINT_VERSION})${NC}"
			else
				if [ -n "$installed_version" ]; then
					echo -e "${YELLOW}⚠ golangci-lint v${installed_version} is older than required v${GOLANGCI_LINT_VERSION}, upgrading...${NC}"
				else
					echo -e "${YELLOW}⚠ Could not determine golangci-lint version, installing v${GOLANGCI_LINT_VERSION}...${NC}"
				fi
				if install_golangci_lint_binary; then
					echo -e "${GREEN}✓ golangci-lint installed successfully${NC}"
				else
					exit 1
				fi
			fi
		else
			if install_golangci_lint_binary; then
				echo -e "${GREEN}✓ golangci-lint installed successfully${NC}"
			else
				exit 1
			fi
		fi
	fi # golangci-lint

	# Install osv-scanner (multi-ecosystem vulnerability scanner)
	if should_install "osv-scanner"; then
		echo -e "${BLUE}Installing osv-scanner...${NC}"
		OSV_SCANNER_VERSION=$(get_tool_version "osv_scanner") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install osv-scanner v${OSV_SCANNER_VERSION}"
		elif keep_installed osv-scanner; then
			echo -e "${GREEN}✓ osv-scanner already installed${NC}"
		else
			os=$(uname -s | tr '[:upper:]' '[:lower:]')
			arch=$(uname -m)
			case "$arch" in
			x86_64 | amd64) arch_name="amd64" ;;
			aarch64 | arm64) arch_name="arm64" ;;
			*) echo -e "${RED}✗ Unsupported architecture: $arch${NC}" && exit 1 ;;
			esac
			binary_url="https://github.com/google/osv-scanner/releases/download/v${OSV_SCANNER_VERSION}/osv-scanner_${os}_${arch_name}"
			checksum_url="https://github.com/google/osv-scanner/releases/download/v${OSV_SCANNER_VERSION}/osv-scanner_SHA256SUMS"
			tmpdir=$(mktemp -d)
			if download_with_retries "$binary_url" "$tmpdir/osv-scanner" 3; then
				chmod +x "$tmpdir/osv-scanner"
				# Require checksum verification before installing
				if ! download_with_retries "$checksum_url" "$tmpdir/checksums.txt" 3; then
					echo -e "${RED}✗ Failed to download checksum file for osv-scanner${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				echo -e "${BLUE}Verifying checksum for osv-scanner...${NC}"
				expected=$(grep "osv-scanner_${os}_${arch_name}$" "$tmpdir/checksums.txt" | awk '{print $1}')
				if [ -z "$expected" ]; then
					echo -e "${RED}✗ No checksum entry for osv-scanner_${os}_${arch_name}${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				if command -v sha256sum >/dev/null 2>&1; then
					actual=$(sha256sum "$tmpdir/osv-scanner" | awk '{print $1}')
				elif command -v shasum >/dev/null 2>&1; then
					actual=$(shasum -a 256 "$tmpdir/osv-scanner" | awk '{print $1}')
				else
					echo -e "${RED}✗ No sha256sum or shasum available for checksum verification${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				if [ "$expected" != "$actual" ]; then
					echo -e "${RED}✗ Checksum mismatch for osv-scanner${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				echo -e "${GREEN}✓ Checksum verified${NC}"
				mv "$tmpdir/osv-scanner" "$BIN_DIR/osv-scanner"
				rm -rf "$tmpdir"
				echo -e "${GREEN}✓ osv-scanner installed successfully${NC}"
			else
				echo -e "${RED}✗ Failed to download osv-scanner${NC}"
				rm -rf "$tmpdir"
				exit 1
			fi
		fi
	fi # osv-scanner

	# Install trivy (vulnerability, misconfiguration, secret and license
	# scanner). Binary only: the vulnerability database is never bundled.
	# lintro reports a scan that cannot load the database as incomplete, with
	# instructions to run 'trivy fs --download-db-only .' or set TRIVY_CACHE_DIR.
	if should_install "trivy"; then
		echo -e "${BLUE}Installing trivy...${NC}"
		TRIVY_VERSION=$(get_tool_version "trivy") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install trivy v${TRIVY_VERSION}"
		elif keep_installed trivy; then
			echo -e "${GREEN}✓ trivy already installed${NC}"
		else
			tmpdir=$(mktemp -d)
			case "$(uname -s)" in
			Linux) os_name="Linux" ;;
			Darwin) os_name="macOS" ;;
			*) echo -e "${RED}✗ Unsupported OS for trivy: $(uname -s)${NC}" && exit 1 ;;
			esac
			arch=$(uname -m)
			case "$arch" in
			x86_64 | amd64) arch_name="64bit" ;;
			aarch64 | arm64) arch_name="ARM64" ;;
			*) echo -e "${RED}✗ Unsupported architecture: $arch${NC}" && exit 1 ;;
			esac
			asset="trivy_${TRIVY_VERSION}_${os_name}-${arch_name}.tar.gz"
			base_url="https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}"
			if download_with_retries "${base_url}/${asset}" "$tmpdir/trivy.tar.gz" 3; then
				# Require checksum verification before installing
				if ! download_with_retries "${base_url}/trivy_${TRIVY_VERSION}_checksums.txt" "$tmpdir/checksums.txt" 3; then
					echo -e "${RED}✗ Failed to download checksum file for trivy${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				echo -e "${BLUE}Verifying checksum for trivy...${NC}"
				expected=$(awk -v name="$asset" '$2 == name {print $1}' "$tmpdir/checksums.txt")
				if [ -z "$expected" ]; then
					echo -e "${RED}✗ Checksum entry not found for ${asset} in ${tmpdir}/checksums.txt${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				if command -v sha256sum >/dev/null 2>&1; then
					actual=$(sha256sum "$tmpdir/trivy.tar.gz" | awk '{print $1}')
				elif command -v shasum >/dev/null 2>&1; then
					actual=$(shasum -a 256 "$tmpdir/trivy.tar.gz" | awk '{print $1}')
				else
					echo -e "${RED}✗ Unable to compute checksum: no hash tool found (sha256sum or shasum required)${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				if [ "$expected" != "$actual" ]; then
					echo -e "${RED}✗ Checksum mismatch for trivy (expected: $expected, got: $actual)${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				echo -e "${GREEN}✓ Checksum verified${NC}"
				if ! tar -xzf "$tmpdir/trivy.tar.gz" -C "$tmpdir" trivy ||
					! cp "$tmpdir/trivy" "$BIN_DIR/trivy" ||
					! chmod +x "$BIN_DIR/trivy"; then
					echo -e "${RED}✗ Failed to install the trivy binary into ${BIN_DIR}${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				echo -e "${GREEN}✓ trivy installed successfully${NC}"
			else
				echo -e "${RED}✗ Failed to download trivy${NC}"
				rm -rf "$tmpdir"
				exit 1
			fi
			rm -rf "$tmpdir"
		fi
	fi # trivy

	# Install trufflehog (secret detection with optional verification)
	if should_install "trufflehog"; then
		echo -e "${BLUE}Installing trufflehog...${NC}"
		TRUFFLEHOG_VERSION=$(get_tool_version "trufflehog") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install trufflehog v${TRUFFLEHOG_VERSION}"
		elif keep_installed trufflehog; then
			echo -e "${GREEN}✓ trufflehog already installed${NC}"
		else
			tmpdir=$(mktemp -d)
			os=$(uname -s | tr '[:upper:]' '[:lower:]')
			arch=$(uname -m)
			case "$arch" in
			x86_64 | amd64) arch_name="amd64" ;;
			aarch64 | arm64) arch_name="arm64" ;;
			*) echo -e "${RED}✗ Unsupported architecture: $arch${NC}" && exit 1 ;;
			esac
			tgz_url="https://github.com/trufflesecurity/trufflehog/releases/download/v${TRUFFLEHOG_VERSION}/trufflehog_${TRUFFLEHOG_VERSION}_${os}_${arch_name}.tar.gz"
			checksum_url="https://github.com/trufflesecurity/trufflehog/releases/download/v${TRUFFLEHOG_VERSION}/trufflehog_${TRUFFLEHOG_VERSION}_checksums.txt"
			if download_with_retries "$tgz_url" "$tmpdir/trufflehog.tar.gz" 3; then
				# Require checksum verification before installing
				if ! download_with_retries "$checksum_url" "$tmpdir/checksums.txt" 3; then
					echo -e "${RED}✗ Failed to download checksum file for trufflehog${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				echo -e "${BLUE}Verifying checksum for trufflehog...${NC}"
				expected=$(grep "trufflehog_${TRUFFLEHOG_VERSION}_${os}_${arch_name}.tar.gz" "$tmpdir/checksums.txt" | awk '{print $1}')
				if [ -z "$expected" ]; then
					echo -e "${RED}✗ Checksum entry not found for trufflehog_${TRUFFLEHOG_VERSION}_${os}_${arch_name}.tar.gz in ${tmpdir}/checksums.txt${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				if command -v sha256sum >/dev/null 2>&1; then
					actual=$(sha256sum "$tmpdir/trufflehog.tar.gz" | awk '{print $1}')
				elif command -v shasum >/dev/null 2>&1; then
					actual=$(shasum -a 256 "$tmpdir/trufflehog.tar.gz" | awk '{print $1}')
				else
					echo -e "${RED}✗ Unable to compute checksum: no hash tool found (sha256sum or shasum required)${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				if [ "$expected" != "$actual" ]; then
					echo -e "${RED}✗ Checksum mismatch for trufflehog (expected: $expected, got: $actual)${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				echo -e "${GREEN}✓ Checksum verified${NC}"
				tar -xzf "$tmpdir/trufflehog.tar.gz" -C "$tmpdir"
				cp "$tmpdir/trufflehog" "$BIN_DIR/trufflehog"
				chmod +x "$BIN_DIR/trufflehog"
				echo -e "${GREEN}✓ trufflehog installed successfully${NC}"
			else
				echo -e "${RED}✗ Failed to download trufflehog${NC}"
				rm -rf "$tmpdir"
				exit 1
			fi
			rm -rf "$tmpdir"
		fi
	fi # trufflehog

	if should_install "actionlint"; then
		# Install actionlint (GitHub Actions workflow linter)
		# Prebuilt binaries: https://github.com/rhysd/actionlint/releases
		echo -e "${BLUE}Installing actionlint...${NC}"
		ACTIONLINT_VERSION="v$(get_tool_version "actionlint")" || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install actionlint ${ACTIONLINT_VERSION}"
		else
			tmpdir=$(mktemp -d)
			os=$(uname -s)
			arch=$(uname -m)
			case "$os" in
			Darwin) os_name="darwin" ;;
			Linux) os_name="linux" ;;
			*) os_name="linux" ;;
			esac
			case "$arch" in
			x86_64 | amd64) arch_name="amd64" ;;
			aarch64 | arm64) arch_name="arm64" ;;
			*) echo -e "${RED}✗ Unsupported architecture: $arch${NC}" && exit 1 ;;
			esac
			tgz_url="https://github.com/rhysd/actionlint/releases/download/${ACTIONLINT_VERSION}/actionlint_${ACTIONLINT_VERSION#v}_${os_name}_${arch_name}.tar.gz"
			tgz_name="actionlint_${ACTIONLINT_VERSION#v}_${os_name}_${arch_name}.tar.gz"
			if download_with_retries "$tgz_url" "$tmpdir/actionlint.tgz" 3; then
				# Require checksum verification before installing
				checksum_url="https://github.com/rhysd/actionlint/releases/download/${ACTIONLINT_VERSION}/actionlint_${ACTIONLINT_VERSION#v}_checksums.txt"
				if ! download_with_retries "$checksum_url" "$tmpdir/checksums.txt" 3; then
					echo -e "${RED}✗ Failed to download checksum file for actionlint${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				echo -e "${BLUE}Verifying checksum for actionlint...${NC}"
				expected=$(grep "$tgz_name" "$tmpdir/checksums.txt" | awk '{print $1}')
				if [ -z "$expected" ]; then
					echo -e "${RED}✗ Checksum entry not found for ${tgz_name}${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				if command -v sha256sum >/dev/null 2>&1; then
					actual=$(sha256sum "$tmpdir/actionlint.tgz" | awk '{print $1}')
				elif command -v shasum >/dev/null 2>&1; then
					actual=$(shasum -a 256 "$tmpdir/actionlint.tgz" | awk '{print $1}')
				else
					echo -e "${RED}✗ No hash tool found (sha256sum or shasum required)${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				if [ "$expected" != "$actual" ]; then
					echo -e "${RED}✗ Checksum mismatch for actionlint (expected: $expected, got: $actual)${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				echo -e "${GREEN}✓ Checksum verified${NC}"
				if ! tar -xzf "$tmpdir/actionlint.tgz" -C "$tmpdir" >/dev/null 2>&1; then
					echo -e "${RED}✗ Failed to extract actionlint archive${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				if [ -f "$tmpdir/actionlint" ]; then
					cp "$tmpdir/actionlint" "$BIN_DIR/actionlint"
					chmod +x "$BIN_DIR/actionlint"
					echo -e "${GREEN}✓ actionlint installed successfully${NC}"
				else
					echo -e "${RED}✗ Could not find extracted actionlint binary${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
			else
				echo -e "${RED}✗ Failed to download actionlint prebuilt binary${NC}"
				rm -rf "$tmpdir"
				exit 1
			fi
			rm -rf "$tmpdir" || true
		fi
	fi # actionlint

	if should_install "shfmt"; then
		# Install shfmt (shell script formatter)
		echo -e "${BLUE}Installing shfmt...${NC}"
		SHFMT_VERSION=$(get_tool_version "shfmt") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install shfmt v${SHFMT_VERSION}"
		elif keep_installed shfmt; then
			echo -e "${GREEN}✓ shfmt already installed${NC}"
		else
			os=$(uname -s | tr '[:upper:]' '[:lower:]')
			arch=$(uname -m)
			case "$arch" in
			x86_64 | amd64) arch="amd64" ;;
			aarch64 | arm64) arch="arm64" ;;
			esac
			binary_url="https://github.com/mvdan/sh/releases/download/v${SHFMT_VERSION}/shfmt_v${SHFMT_VERSION}_${os}_${arch}"
			if download_with_retries "$binary_url" "$BIN_DIR/shfmt" 3; then
				chmod +x "$BIN_DIR/shfmt"
				echo -e "${GREEN}✓ shfmt installed successfully${NC}"
			else
				echo -e "${RED}✗ Failed to download shfmt${NC}"
				exit 1
			fi
		fi
	fi # shfmt

	if should_install "vale"; then
		# Install vale (prose/documentation linter)
		# Prebuilt binaries: https://github.com/errata-ai/vale/releases
		echo -e "${BLUE}Installing vale...${NC}"
		VALE_VERSION=$(get_tool_version "vale") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install vale v${VALE_VERSION}"
		elif keep_installed vale; then
			echo -e "${GREEN}✓ vale already installed${NC}"
		else
			tmpdir=$(mktemp -d)
			os=$(uname -s)
			arch=$(uname -m)
			case "$os" in
			Darwin) os_name="macOS" ;;
			Linux) os_name="Linux" ;;
			*) os_name="Linux" ;;
			esac
			case "$arch" in
			x86_64 | amd64) arch_name="64-bit" ;;
			aarch64 | arm64) arch_name="arm64" ;;
			*) echo -e "${RED}✗ Unsupported architecture: $arch${NC}" && rm -rf "$tmpdir" && exit 1 ;;
			esac
			tgz_name="vale_${VALE_VERSION}_${os_name}_${arch_name}.tar.gz"
			tgz_url="https://github.com/errata-ai/vale/releases/download/v${VALE_VERSION}/${tgz_name}"
			if download_with_retries "$tgz_url" "$tmpdir/vale.tgz" 3; then
				# Require checksum verification before installing
				checksum_url="https://github.com/errata-ai/vale/releases/download/v${VALE_VERSION}/vale_${VALE_VERSION}_checksums.txt"
				if ! download_with_retries "$checksum_url" "$tmpdir/checksums.txt" 3; then
					echo -e "${RED}✗ Failed to download checksum file for vale${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				echo -e "${BLUE}Verifying checksum for vale...${NC}"
				expected=$(grep "$tgz_name" "$tmpdir/checksums.txt" | awk '{print $1}')
				if [ -z "$expected" ]; then
					echo -e "${RED}✗ Checksum entry not found for ${tgz_name}${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				if command -v sha256sum >/dev/null 2>&1; then
					actual=$(sha256sum "$tmpdir/vale.tgz" | awk '{print $1}')
				elif command -v shasum >/dev/null 2>&1; then
					actual=$(shasum -a 256 "$tmpdir/vale.tgz" | awk '{print $1}')
				else
					echo -e "${RED}✗ No hash tool found (sha256sum or shasum required)${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				if [ "$expected" != "$actual" ]; then
					echo -e "${RED}✗ Checksum mismatch for vale (expected: $expected, got: $actual)${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				echo -e "${GREEN}✓ Checksum verified${NC}"
				if ! tar -xzf "$tmpdir/vale.tgz" -C "$tmpdir" >/dev/null 2>&1; then
					echo -e "${RED}✗ Failed to extract vale archive${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				if [ -f "$tmpdir/vale" ]; then
					cp "$tmpdir/vale" "$BIN_DIR/vale"
					chmod +x "$BIN_DIR/vale"
					echo -e "${GREEN}✓ vale installed successfully${NC}"
				else
					echo -e "${RED}✗ Could not find extracted vale binary${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
			else
				echo -e "${RED}✗ Failed to download vale prebuilt binary${NC}"
				rm -rf "$tmpdir"
				exit 1
			fi
			rm -rf "$tmpdir" || true
		fi
	fi # vale

	# Shared helper: ensure Rust toolchain is installed with the required component.
	# Called by both the rustfmt and clippy blocks to avoid duplicating toolchain setup.
	# Usage: ensure_rust_toolchain <component>  (e.g. "rustfmt" or "clippy")
	ensure_rust_toolchain() {
		local component="$1"

		if [ -z "${RUST_TOOLCHAIN_VERSION:-}" ]; then
			# Clippy versions match Rust release versions (clippy 1.94.0 = Rust 1.94.0).
			# rustfmt/clippy pins bump only alongside rustc (#2205). Take
			# max(rustc, clippy) so a drifted pair still installs a toolchain
			# that can provide both components.
			local _rustc_ver _clippy_ver
			_rustc_ver=$(get_tool_version "rustc" 2>/dev/null || echo "")
			_clippy_ver=$(get_tool_version "clippy" 2>/dev/null || echo "")

			if [ -n "$_rustc_ver" ] && [ -n "$_clippy_ver" ]; then
				RUST_TOOLCHAIN_VERSION=$(printf '%s\n%s\n' "$_rustc_ver" "$_clippy_ver" | sort -V | tail -1)
			elif [ -n "$_rustc_ver" ]; then
				RUST_TOOLCHAIN_VERSION="$_rustc_ver"
			elif [ -n "$_clippy_ver" ]; then
				RUST_TOOLCHAIN_VERSION="$_clippy_ver"
			else
				RUST_TOOLCHAIN_VERSION="stable"
				echo -e "${YELLOW}⚠ Rust toolchain version not found in manifest; using stable${NC}"
			fi
			log_verbose "Pinned Rust toolchain version: ${RUST_TOOLCHAIN_VERSION}"
		fi

		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install Rust toolchain (${RUST_TOOLCHAIN_VERSION}) with ${component}"
			return 0
		fi

		# Check if toolchain + component already available.
		# clippy is a cargo subcommand, not a standalone binary.
		_component_available() {
			if [ "$1" = "clippy" ]; then
				cargo clippy --version &>/dev/null
			else
				command -v "$1" &>/dev/null
			fi
		}
		if command -v rustc &>/dev/null && _component_available "$component"; then
			if [ "$RUST_TOOLCHAIN_VERSION" = "stable" ]; then
				echo -e "${GREEN}✓ ${component} already installed${NC}"
				return 0
			fi
			installed_version=$(rustc --version 2>/dev/null | awk '{print $2}')
			if [ -n "$installed_version" ] && [ "$installed_version" = "$RUST_TOOLCHAIN_VERSION" ]; then
				echo -e "${GREEN}✓ ${component} already installed${NC}"
				return 0
			fi
			echo -e "${YELLOW}⚠ rustc version ${installed_version:-unknown} != ${RUST_TOOLCHAIN_VERSION}, reinstalling...${NC}"
		fi

		# Install rustup if not present
		if ! command -v rustup &>/dev/null; then
			echo -e "${YELLOW}Installing rustup...${NC}"
			curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y \
				--default-toolchain "$RUST_TOOLCHAIN_VERSION" \
				--profile minimal --component "$component"
			# Source cargo environment (respect CARGO_HOME if set)
			cargo_env="${CARGO_HOME:-$HOME/.cargo}/env"
			if [ -f "$cargo_env" ]; then
				# SC1090: cargo env is created by rustup installer at runtime
				# shellcheck disable=SC1090
				source "$cargo_env"
			fi
		else
			echo -e "${YELLOW}rustup already installed, ensuring ${component}...${NC}"
			if [ "$RUST_TOOLCHAIN_VERSION" = "stable" ]; then
				rustup update stable
				rustup component add "$component"
			else
				rustup toolchain install "$RUST_TOOLCHAIN_VERSION" --profile minimal
				rustup default "$RUST_TOOLCHAIN_VERSION"
				rustup component add "$component" --toolchain "$RUST_TOOLCHAIN_VERSION"
			fi
		fi

		# Verify
		if ! _component_available "$component"; then
			echo -e "${RED}✗ Failed to install ${component}${NC}"
			exit 1
		fi
		if [ "$RUST_TOOLCHAIN_VERSION" != "stable" ]; then
			installed_version=$(rustc --version 2>/dev/null | awk '{print $2}')
			if [ -z "$installed_version" ] || [ "$installed_version" != "$RUST_TOOLCHAIN_VERSION" ]; then
				echo -e "${RED}✗ rustc version mismatch (expected ${RUST_TOOLCHAIN_VERSION}, got ${installed_version:-unknown})${NC}"
				exit 1
			fi
		fi
		echo -e "${GREEN}✓ ${component} installed successfully${NC}"
	}

	if should_install "rustfmt"; then
		echo -e "${BLUE}Installing rustfmt...${NC}"
		ensure_rust_toolchain "rustfmt"
	fi # rustfmt

	if should_install "clippy"; then
		echo -e "${BLUE}Installing clippy...${NC}"
		# clippy is invoked via cargo, verify with cargo clippy
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install clippy"
		elif command -v cargo &>/dev/null && cargo clippy --version &>/dev/null; then
			echo -e "${GREEN}✓ clippy already installed${NC}"
		else
			ensure_rust_toolchain "clippy"
		fi
	fi # clippy

	if should_install "buf"; then
		# Install buf (Protocol Buffer linter and formatter)
		echo -e "${BLUE}Installing buf...${NC}"
		BUF_VERSION=$(get_tool_version "buf") || exit 1
		# An already-present buf only counts when it satisfies the pinned
		# version; a stale binary would otherwise fail lintro's min_version
		# check at runtime.
		buf_needs_install=1
		if [ $DRY_RUN -eq 0 ] && keep_installed buf; then
			# A failed buf binary or unparseable --version must not abort
			# the installer under set -euo pipefail; treat that as "not
			# installed" so the download branch still runs.
			installed_version=$(
				buf --version 2>/dev/null |
					grep -oE '[0-9]+\.[0-9]+\.[0-9]+' |
					head -1 || true
			)
			if [ -n "$installed_version" ] && version_ge "$installed_version" "$BUF_VERSION"; then
				echo -e "${GREEN}✓ buf v${installed_version} already installed (>= v${BUF_VERSION})${NC}"
				buf_needs_install=0
			else
				echo -e "${YELLOW}⚠ Installing buf v${BUF_VERSION}...${NC}"
			fi
		fi
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install buf v${BUF_VERSION}"
		elif [ $buf_needs_install -eq 1 ]; then
			# buf release assets are named buf-$(uname -s)-$(uname -m), e.g.
			# buf-Linux-x86_64, buf-Linux-aarch64, buf-Darwin-arm64.
			os=$(uname -s)
			arch=$(uname -m)
			case "$arch" in
			amd64) arch="x86_64" ;;
			esac
			tmpdir=$(mktemp -d)
			asset="buf-${os}-${arch}"
			binary_url="https://github.com/bufbuild/buf/releases/download/v${BUF_VERSION}/${asset}"
			checksum_url="https://github.com/bufbuild/buf/releases/download/v${BUF_VERSION}/sha256.txt"
			if download_with_retries "$binary_url" "$tmpdir/buf" 3; then
				# Require checksum verification before installing
				if ! download_with_retries "$checksum_url" "$tmpdir/sha256.txt" 3; then
					echo -e "${RED}✗ Failed to download checksum file for buf${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				echo -e "${BLUE}Verifying checksum for buf...${NC}"
				expected=$(grep " ${asset}$" "$tmpdir/sha256.txt" | awk '{print $1}')
				if [ -z "$expected" ]; then
					echo -e "${RED}✗ No checksum entry for ${asset}${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				if command -v sha256sum >/dev/null 2>&1; then
					actual=$(sha256sum "$tmpdir/buf" | awk '{print $1}')
				elif command -v shasum >/dev/null 2>&1; then
					actual=$(shasum -a 256 "$tmpdir/buf" | awk '{print $1}')
				else
					echo -e "${RED}✗ No sha256sum or shasum available for checksum verification${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				if [ "$expected" != "$actual" ]; then
					echo -e "${RED}✗ Checksum mismatch for buf (expected: $expected, got: $actual)${NC}"
					rm -rf "$tmpdir"
					exit 1
				fi
				echo -e "${GREEN}✓ Checksum verified${NC}"
				mv "$tmpdir/buf" "$BIN_DIR/buf"
				chmod +x "$BIN_DIR/buf"
				echo -e "${GREEN}✓ buf installed successfully${NC}"
			else
				echo -e "${RED}✗ Failed to download buf${NC}"
				rm -rf "$tmpdir"
				exit 1
			fi
			rm -rf "$tmpdir"
		fi
	fi # buf

	if should_install "cargo-audit"; then
		# Install cargo-audit (Rust dependency vulnerability scanner)
		# Prefer pre-built binary from cargo-quickinstall to avoid 20+ minute compile times
		echo -e "${BLUE}Installing cargo-audit...${NC}"
		CARGO_AUDIT_VERSION=$(get_tool_version "cargo_audit") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install cargo-audit==${CARGO_AUDIT_VERSION}"
		elif command -v cargo-audit &>/dev/null; then
			echo -e "${GREEN}✓ cargo-audit already installed${NC}"
		else
			cargo_audit_installed=false
			# Try pre-built binary from cargo-quickinstall first (much faster than cargo install)
			tmpdir=$(mktemp -d)
			os=$(uname -s | tr '[:upper:]' '[:lower:]')
			arch=$(uname -m)
			case "$arch" in
			x86_64 | amd64) target="x86_64-unknown-linux-gnu" ;;
			aarch64 | arm64) target="aarch64-unknown-linux-gnu" ;;
			*) target="" ;;
			esac
			# cargo-quickinstall only provides linux binaries
			if [[ "$os" == "linux" ]] && [[ -n "$target" ]]; then
				tgz_url="https://github.com/cargo-bins/cargo-quickinstall/releases/download/cargo-audit-${CARGO_AUDIT_VERSION}/cargo-audit-${CARGO_AUDIT_VERSION}-${target}.tar.gz"
				echo -e "${YELLOW}Trying pre-built binary from cargo-quickinstall...${NC}"
				if download_with_retries "$tgz_url" "$tmpdir/cargo-audit.tar.gz" 3; then
					tar -xzf "$tmpdir/cargo-audit.tar.gz" -C "$tmpdir"
					if [ -f "$tmpdir/cargo-audit" ]; then
						cp "$tmpdir/cargo-audit" "$BIN_DIR/cargo-audit"
						chmod +x "$BIN_DIR/cargo-audit"
						echo -e "${GREEN}✓ cargo-audit installed from pre-built binary${NC}"
						cargo_audit_installed=true
					fi
				fi
			fi
			rm -rf "$tmpdir"

			# Fallback to cargo install if pre-built binary not available
			if [ "$cargo_audit_installed" = false ] && command -v cargo &>/dev/null; then
				echo -e "${YELLOW}Pre-built binary not available, falling back to cargo install...${NC}"
				ensure_cargo_audit_deps
				if cargo install cargo-audit --locked --version "$CARGO_AUDIT_VERSION"; then
					echo -e "${GREEN}✓ cargo-audit installed via cargo${NC}"
					cargo_audit_installed=true
				fi
			fi

			if [ "$cargo_audit_installed" = false ]; then
				echo -e "${YELLOW}⚠ Failed to install cargo-audit (optional tool)${NC}"
			fi
		fi
	fi # cargo-audit

	if should_install "cargo-deny"; then
		# Install cargo-deny (Rust dependency license/advisory checker)
		# Prefer pre-built binary from cargo-quickinstall to avoid long compile times
		echo -e "${BLUE}Installing cargo-deny...${NC}"
		CARGO_DENY_VERSION=$(get_tool_version "cargo_deny") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install cargo-deny==${CARGO_DENY_VERSION}"
		elif command -v cargo-deny &>/dev/null; then
			echo -e "${GREEN}✓ cargo-deny already installed${NC}"
		else
			cargo_deny_installed=false
			# Try pre-built binary from cargo-quickinstall first (much faster than cargo install)
			tmpdir=$(mktemp -d)
			os=$(uname -s | tr '[:upper:]' '[:lower:]')
			arch=$(uname -m)
			case "$arch" in
			x86_64 | amd64) target="x86_64-unknown-linux-gnu" ;;
			aarch64 | arm64) target="aarch64-unknown-linux-gnu" ;;
			*) target="" ;;
			esac
			# cargo-quickinstall only provides linux binaries
			if [[ "$os" == "linux" ]] && [[ -n "$target" ]]; then
				tgz_url="https://github.com/cargo-bins/cargo-quickinstall/releases/download/cargo-deny-${CARGO_DENY_VERSION}/cargo-deny-${CARGO_DENY_VERSION}-${target}.tar.gz"
				echo -e "${YELLOW}Trying pre-built binary from cargo-quickinstall...${NC}"
				if download_with_retries "$tgz_url" "$tmpdir/cargo-deny.tar.gz" 3; then
					tar -xzf "$tmpdir/cargo-deny.tar.gz" -C "$tmpdir"
					if [ -f "$tmpdir/cargo-deny" ]; then
						cp "$tmpdir/cargo-deny" "$BIN_DIR/cargo-deny"
						chmod +x "$BIN_DIR/cargo-deny"
						echo -e "${GREEN}✓ cargo-deny installed from pre-built binary${NC}"
						cargo_deny_installed=true
					fi
				fi
			fi
			rm -rf "$tmpdir"

			# Fallback to cargo install if pre-built binary not available
			if [ "$cargo_deny_installed" = false ] && command -v cargo &>/dev/null; then
				echo -e "${YELLOW}Pre-built binary not available, falling back to cargo install...${NC}"
				ensure_cargo_audit_deps
				if cargo install cargo-deny --locked --version "$CARGO_DENY_VERSION"; then
					echo -e "${GREEN}✓ cargo-deny installed via cargo${NC}"
					cargo_deny_installed=true
				fi
			fi

			if [ "$cargo_deny_installed" = false ]; then
				echo -e "${YELLOW}⚠ Failed to install cargo-deny (optional tool)${NC}"
			fi
		fi
	fi # cargo-deny

	if should_install "typos"; then
		# Install typos (source-code spell checker; crate "typos-cli", binary "typos")
		# Prefer pre-built binary from cargo-quickinstall to avoid long compile times
		echo -e "${BLUE}Installing typos...${NC}"
		TYPOS_VERSION=$(get_tool_version "typos") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install typos-cli==${TYPOS_VERSION}"
		elif command -v typos &>/dev/null; then
			echo -e "${GREEN}✓ typos already installed${NC}"
		else
			typos_installed=false
			# Try pre-built binary from cargo-quickinstall first (much faster than cargo install)
			tmpdir=$(mktemp -d)
			os=$(uname -s | tr '[:upper:]' '[:lower:]')
			arch=$(uname -m)
			case "$arch" in
			x86_64 | amd64) target="x86_64-unknown-linux-gnu" ;;
			aarch64 | arm64) target="aarch64-unknown-linux-gnu" ;;
			*) target="" ;;
			esac
			# cargo-quickinstall only provides linux binaries
			if [[ "$os" == "linux" ]] && [[ -n "$target" ]]; then
				tgz_url="https://github.com/cargo-bins/cargo-quickinstall/releases/download/typos-cli-${TYPOS_VERSION}/typos-cli-${TYPOS_VERSION}-${target}.tar.gz"
				echo -e "${YELLOW}Trying pre-built binary from cargo-quickinstall...${NC}"
				if download_with_retries "$tgz_url" "$tmpdir/typos.tar.gz" 3; then
					tar -xzf "$tmpdir/typos.tar.gz" -C "$tmpdir"
					if [ -f "$tmpdir/typos" ]; then
						cp "$tmpdir/typos" "$BIN_DIR/typos"
						chmod +x "$BIN_DIR/typos"
						echo -e "${GREEN}✓ typos installed from pre-built binary${NC}"
						typos_installed=true
					fi
				fi
			fi
			rm -rf "$tmpdir"

			# Fallback to cargo install if pre-built binary not available
			if [ "$typos_installed" = false ] && command -v cargo &>/dev/null; then
				echo -e "${YELLOW}Pre-built binary not available, falling back to cargo install...${NC}"
				if cargo install typos-cli --locked --version "$TYPOS_VERSION"; then
					# cargo install writes to $CARGO_HOME/bin; copy into BIN_DIR
					# so later verification via command -v / PATH finds it.
					cargo_bin="${CARGO_HOME:-$HOME/.cargo}/bin/typos"
					if [ -x "$cargo_bin" ]; then
						cp "$cargo_bin" "$BIN_DIR/typos"
						chmod +x "$BIN_DIR/typos"
					fi
					if command -v typos &>/dev/null || [ -x "$BIN_DIR/typos" ]; then
						echo -e "${GREEN}✓ typos installed via cargo${NC}"
						typos_installed=true
					else
						echo -e "${YELLOW}⚠ cargo install succeeded but typos not on PATH${NC}"
					fi
				fi
			fi

			# Homebrew fallback for macOS hosts without a Rust toolchain.
			if [ "$typos_installed" = false ] && command -v brew &>/dev/null; then
				echo -e "${YELLOW}Falling back to Homebrew...${NC}"
				if brew install typos-cli; then
					echo -e "${GREEN}✓ typos installed via Homebrew${NC}"
					typos_installed=true
				fi
			fi

			if [ "$typos_installed" = false ]; then
				# typos is part of the default toolset; a silent miss would
				# leave every subsequent lintro run degraded and the
				# verification step reporting a missing tool.
				echo -e "${RED}✗ Failed to install typos (pre-built binary, cargo, and brew all unavailable)${NC}"
				exit 1
			fi
		fi
	fi # typos

	if should_install "ruff"; then
		# Install ruff (Python linting and formatting)
		echo -e "${BLUE}Installing ruff...${NC}"
		RUFF_VERSION=$(get_tool_version "ruff") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install ruff==${RUFF_VERSION}"
		elif install_python_package "ruff" "$RUFF_VERSION"; then
			echo -e "${GREEN}✓ ruff installed successfully${NC}"
		else
			if command -v brew &>/dev/null; then
				echo -e "${YELLOW}Trying Homebrew for ruff...${NC}"
				if [ $DRY_RUN -eq 1 ]; then
					log_info "[DRY-RUN] Would install ruff via brew"
				else
					brew install ruff || {
						echo -e "${RED}✗ Failed to install ruff via Homebrew${NC}"
						exit 1
					}
				fi
				echo -e "${GREEN}✓ ruff installed successfully via Homebrew${NC}"
			else
				echo -e "${RED}✗ Cannot install ruff automatically; please install via your package manager.${NC}"
				exit 1
			fi
		fi
	fi # ruff

	if should_install "black"; then
		# Install black (Python code formatter)
		echo -e "${BLUE}Installing black...${NC}"
		BLACK_VERSION=$(get_tool_version "black") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install black==${BLACK_VERSION}"
		elif install_python_package "black" "$BLACK_VERSION"; then
			echo -e "${GREEN}✓ black installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install black${NC}"
			exit 1
		fi
	fi # black

	if should_install "bandit"; then
		# Install bandit (Python security linter)
		echo -e "${BLUE}Installing bandit...${NC}"
		BANDIT_VERSION=$(get_tool_version "bandit") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install bandit==${BANDIT_VERSION}"
		elif install_python_package "bandit" "$BANDIT_VERSION"; then
			echo -e "${GREEN}✓ bandit installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install bandit${NC}"
			exit 1
		fi
	fi # bandit

	if should_install "mypy"; then
		# Install mypy (Python type checker)
		echo -e "${BLUE}Installing mypy...${NC}"
		MYPY_VERSION=$(get_tool_version "mypy") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install mypy==${MYPY_VERSION}"
		elif install_python_package "mypy" "$MYPY_VERSION"; then
			echo -e "${GREEN}✓ mypy installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install mypy${NC}"
			exit 1
		fi
	fi # mypy

	if should_install "commitlint"; then
		# Install commitlint via bun (Conventional Commits message linting).
		# Its companions (the manifest's install.companions, the shared config
		# @commitlint/config-conventional) are installed alongside so user
		# configs that extend it resolve from the copy beside the CLI. The
		# tools image runs this CLI on real Node.js, which never fetches a
		# missing package at lint time (#3619, #3607).
		echo -e "${BLUE}Installing commitlint...${NC}"

		# Ensure bun is available
		if ! ensure_bun_installed; then
			exit 1
		fi

		# Read versions from _tool_versions.py (single source of truth).
		# Package alias: "@commitlint/cli" -> ToolName.COMMITLINT
		COMMITLINT_VERSION=$(get_tool_version "@commitlint/cli") || exit 1
		COMMITLINT_COMPANIONS=$(get_companion_specs "commitlint") || exit 1
		read -r -a COMMITLINT_COMPANION_SPECS <<<"$COMMITLINT_COMPANIONS"

		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install @commitlint/cli@${COMMITLINT_VERSION} ${COMMITLINT_COMPANIONS} globally via bun"
		elif bun add -g "@commitlint/cli@${COMMITLINT_VERSION}" ${COMMITLINT_COMPANION_SPECS[@]+"${COMMITLINT_COMPANION_SPECS[@]}"}; then
			echo -e "${GREEN}✓ commitlint@${COMMITLINT_VERSION} installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install commitlint${NC}"
			exit 1
		fi
	fi # commitlint

	if should_install "prettier"; then
		# Install prettier via bun (JavaScript/JSON formatting)
		echo -e "${BLUE}Installing prettier...${NC}"

		# Ensure bun is available
		if ! ensure_bun_installed; then
			exit 1
		fi

		# Read prettier version from _tool_versions.py (single source of truth)
		PRETTIER_VERSION=$(get_tool_version "prettier") || exit 1

		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install prettier@${PRETTIER_VERSION} globally via bun"
		elif bun add -g "prettier@${PRETTIER_VERSION}"; then
			echo -e "${GREEN}✓ prettier@${PRETTIER_VERSION} installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install prettier${NC}"
			exit 1
		fi
	fi # prettier

	if should_install "markdownlint" || should_install "markdownlint-cli2"; then
		# Install markdownlint-cli2 via bun (Markdown linting)
		echo -e "${BLUE}Installing markdownlint-cli2...${NC}"

		# Ensure bun is available (should already be installed for prettier)
		if ! ensure_bun_installed; then
			exit 1
		fi

		# Read markdownlint-cli2 version from _tool_versions.py (single source of truth)
		# Uses package alias: "markdownlint-cli2" -> ToolName.MARKDOWNLINT
		MARKDOWNLINT_VERSION=$(get_tool_version "markdownlint-cli2") || exit 1

		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install markdownlint-cli2@${MARKDOWNLINT_VERSION} globally via bun"
		elif bun add -g "markdownlint-cli2@${MARKDOWNLINT_VERSION}"; then
			echo -e "${GREEN}✓ markdownlint-cli2@${MARKDOWNLINT_VERSION} installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install markdownlint-cli2${NC}"
			exit 1
		fi
	fi # markdownlint

	if should_install "html-validate"; then
		# Install html-validate via bun (offline HTML validation)
		echo -e "${BLUE}Installing html-validate...${NC}"

		# Ensure bun is available (should already be installed for prettier)
		if ! ensure_bun_installed; then
			exit 1
		fi

		# Read html-validate version from _tool_versions.py (single source of truth)
		HTML_VALIDATE_VERSION=$(get_tool_version "html-validate") || exit 1

		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install html-validate@${HTML_VALIDATE_VERSION} globally via bun"
		elif bun add -g "html-validate@${HTML_VALIDATE_VERSION}"; then
			echo -e "${GREEN}✓ html-validate@${HTML_VALIDATE_VERSION} installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install html-validate${NC}"
			exit 1
		fi
	fi # html-validate

	if should_install "spectral"; then
		# Install spectral via bun (OpenAPI/AsyncAPI/JSON Schema linting)
		echo -e "${BLUE}Installing spectral...${NC}"

		# Read spectral version from _tool_versions.py (single source of truth)
		# Uses package alias: "@stoplight/spectral-cli" -> ToolName.SPECTRAL
		SPECTRAL_VERSION=$(get_tool_version "@stoplight/spectral-cli") || exit 1

		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install @stoplight/spectral-cli@${SPECTRAL_VERSION} globally via bun"
		elif command -v spectral &>/dev/null; then
			echo -e "${GREEN}✓ spectral already installed${NC}"
		else
			# Ensure bun is available (should already be installed for prettier)
			if ! ensure_bun_installed; then
				exit 1
			fi
			if bun add -g "@stoplight/spectral-cli@${SPECTRAL_VERSION}"; then
				echo -e "${GREEN}✓ @stoplight/spectral-cli@${SPECTRAL_VERSION} installed successfully${NC}"
			else
				echo -e "${RED}✗ Failed to install spectral${NC}"
				exit 1
			fi
		fi
	fi # spectral

	if should_install "semgrep"; then
		# Isolated lockfile install (#2104): never share lintro's resolver.
		echo -e "${BLUE}Installing semgrep (isolated venv)...${NC}"
		SEMGREP_INSTALL_ARGS=()
		if [ "$VERBOSE" -eq 1 ]; then
			SEMGREP_INSTALL_ARGS+=(--verbose)
		fi
		if [ "$INSTALL_MODE" = "--docker" ] || [ "$INSTALL_MODE" = "docker" ]; then
			SEMGREP_INSTALL_ARGS+=(--docker)
		else
			SEMGREP_INSTALL_ARGS+=(--local)
		fi
		SEMGREP_INSTALL_ARGS+=(--bin-dir "$BIN_DIR")
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would run install-semgrep.sh ${SEMGREP_INSTALL_ARGS[*]}"
		elif "$SCRIPT_DIR/install-semgrep.sh" "${SEMGREP_INSTALL_ARGS[@]}"; then
			echo -e "${GREEN}✓ semgrep installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install semgrep${NC}"
			exit 1
		fi
	fi # semgrep

	if should_install "import-linter"; then
		# Install import-linter (Python import-contract checker; binary: lint-imports)
		echo -e "${BLUE}Installing import-linter...${NC}"
		IMPORT_LINTER_VERSION=$(get_tool_version "import-linter") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install import-linter==${IMPORT_LINTER_VERSION}"
		elif install_python_package "import-linter" "$IMPORT_LINTER_VERSION"; then
			# The import-linter distribution installs a console script named
			# lint-imports, so install_python_package (which stages by package
			# name) cannot copy it into BIN_DIR. Stage it here by binary name.
			# A successful pip install that yields no console script means the
			# tool was not delivered, so fail instead of reporting success.
			IMPORT_LINTER_BIN=$(command -v lint-imports 2>/dev/null || true)
			if [ -z "$IMPORT_LINTER_BIN" ] || [ ! -f "$IMPORT_LINTER_BIN" ]; then
				echo -e "${RED}✗ import-linter installed but lint-imports is not on PATH${NC}"
				exit 1
			fi
			if [ "$IMPORT_LINTER_BIN" != "$BIN_DIR/lint-imports" ]; then
				cp "$IMPORT_LINTER_BIN" "$BIN_DIR/lint-imports"
				chmod +x "$BIN_DIR/lint-imports"
				echo -e "${YELLOW}Copied lint-imports to $BIN_DIR${NC}"
			fi
			echo -e "${GREEN}✓ import-linter installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install import-linter${NC}"
			exit 1
		fi
	fi # import-linter

	if should_install "pip-audit"; then
		# Install pip-audit (Python dependency vulnerability scanner)
		echo -e "${BLUE}Installing pip-audit...${NC}"
		PIP_AUDIT_VERSION=$(get_tool_version "pip-audit") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install pip-audit==${PIP_AUDIT_VERSION}"
		elif install_python_package "pip-audit" "$PIP_AUDIT_VERSION"; then
			echo -e "${GREEN}✓ pip-audit installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install pip-audit${NC}"
			exit 1
		fi
	fi # pip-audit

	# Install checkov (Terraform IaC security scanner) into its own venv.
	# checkov pins `packaging>=23.0,<24.0` while lintro pins `packaging>=25.0`,
	# so the two cannot share an environment: `uv pip install checkov` next to
	# lintro either fails to resolve or silently downgrades packaging. `uv tool
	# install` builds an isolated venv and drops only the console script on
	# PATH. The version is the exact TOOL_VERSIONS pin, so the manifest-vs-image
	# gate (which requires equality) stays satisfiable. A requirements file was
	# rejected on purpose: osv-scanner resolves requirements*.txt transitively,
	# so declaring checkov's tree here would fail this repo's own security gate.
	if should_install "checkov"; then
		echo -e "${BLUE}Installing checkov...${NC}"
		CHECKOV_VERSION=$(get_tool_version "checkov") || exit 1
		# UV_TOOL_DIR holds the venv the shim in BIN_DIR points into. In Docker
		# the script runs as root but the container runs as `lintro`, so the
		# default (/root/.local/share/uv/tools) would leave every non-root
		# invocation with an unreadable interpreter behind a shim that is on
		# PATH. Put it under /opt like semgrep's venv, world-readable.
		if [ "$INSTALL_MODE" = "--docker" ] || [ "$INSTALL_MODE" = "docker" ]; then
			CHECKOV_TOOL_DIR="/opt/uv-tools"
		else
			CHECKOV_TOOL_DIR="${UV_TOOL_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/uv/tools}"
		fi
		# --force is deliberate: without it `uv tool install` reports an
		# already-installed tool and leaves the old version in place, so a
		# Renovate pin bump would never take effect and the manifest-vs-image
		# equality gate would fail against a stale binary.
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would run uv tool install checkov==${CHECKOV_VERSION}"
			log_info "[DRY-RUN] Would place the venv under ${CHECKOV_TOOL_DIR}"
		elif ! command -v uv &>/dev/null; then
			# Docker always ships uv, so its absence there is an image bug and
			# must stop the build. Locally every other Python tool degrades to
			# pip/brew when uv is missing, and aborting here would cancel the
			# dozen install blocks that follow, so warn and move on: the
			# verification loop still reports checkov as not found.
			if [ "$INSTALL_MODE" = "--docker" ] || [ "$INSTALL_MODE" = "docker" ]; then
				echo -e "${RED}✗ checkov needs uv, which the image must provide${NC}"
				exit 1
			fi
			# A caller who named checkov asked for this tool specifically, so
			# reporting success after skipping it would be a false contract.
			# An unfiltered run only wanted "everything installable", so it
			# warns and lets the ~15 later blocks finish.
			if [ -n "$TOOL_FILTER" ]; then
				echo -e "${RED}✗ checkov needs uv; install uv first${NC}"
				exit 1
			fi
			echo -e "${YELLOW}⚠ Skipping checkov: uv is required for an isolated install${NC}"
		elif UV_TOOL_DIR="$CHECKOV_TOOL_DIR" UV_TOOL_BIN_DIR="$BIN_DIR" \
			uv tool install --force "checkov==${CHECKOV_VERSION}"; then
			# Docker builds as root and runs as `lintro`, so the venv this
			# install just created has to be world-traversable. Scoped to
			# checkov's own venv: CHECKOV_TOOL_DIR is the shared uv tool root,
			# and locally that is the user's own, holding venvs this installer
			# never created. A failure here leaves an unusable image, so it is
			# not swallowed.
			if [ "$INSTALL_MODE" = "--docker" ] || [ "$INSTALL_MODE" = "docker" ]; then
				chmod -R a+rX "$CHECKOV_TOOL_DIR/checkov" || {
					echo -e "${RED}✗ Could not make the checkov venv world-readable${NC}"
					exit 1
				}
			fi
			echo -e "${GREEN}✓ checkov installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install checkov${NC}"
			exit 1
		fi
	fi # checkov

	# Install cppcheck (C/C++ static analysis) via system package manager.
	# cppcheck ships no portable single binary; it is provided by Homebrew
	# (macOS) and apt (Debian/Ubuntu). In Docker it is pre-installed via the
	# Dockerfile apt layer, so the already-installed branch short-circuits.
	#
	# Because every path installs whatever the package manager ships, the
	# version cannot be pinned at install time. It is therefore verified
	# afterwards against the manifest ``min_version`` floor: below it lintro
	# skips the tool at runtime, so accepting it here would let setup finish
	# green while C/C++ analysis silently never runs.
	if should_install "cppcheck"; then
		echo -e "${BLUE}Installing cppcheck...${NC}"
		CPPCHECK_MIN_VERSION=$(get_tool_min_version "cppcheck") || exit 1
		cppcheck_needs_verify=1
		if [ $DRY_RUN -eq 1 ]; then
			# No version is pinned at install time: brew and apt supply
			# whatever the distribution ships, and the floor is enforced
			# afterwards. Saying "would install v<pin>" would misdescribe it.
			log_info "[DRY-RUN] Would install the cppcheck package provided by brew/apt (unpinned)"
			log_info "[DRY-RUN] Would verify cppcheck >= v${CPPCHECK_MIN_VERSION}"
			cppcheck_needs_verify=0
		elif command -v cppcheck &>/dev/null; then
			echo -e "${GREEN}✓ cppcheck already installed${NC}"
		elif command -v brew &>/dev/null; then
			if brew install cppcheck; then
				echo -e "${GREEN}✓ cppcheck installed successfully via Homebrew${NC}"
			else
				echo -e "${RED}✗ Failed to install cppcheck via Homebrew${NC}"
				exit 1
			fi
		elif command -v apt-get &>/dev/null; then
			cppcheck_apt="apt-get"
			if [ "$(id -u)" -ne 0 ]; then
				if command -v sudo &>/dev/null; then
					cppcheck_apt="sudo apt-get"
				else
					echo -e "${RED}✗ cppcheck needs apt-get but sudo is unavailable${NC}"
					exit 1
				fi
			fi
			if $cppcheck_apt update && $cppcheck_apt install -y --no-install-recommends cppcheck; then
				echo -e "${GREEN}✓ cppcheck installed successfully via apt${NC}"
			else
				echo -e "${RED}✗ Failed to install cppcheck via apt${NC}"
				exit 1
			fi
		else
			echo -e "${RED}✗ Cannot install cppcheck automatically; install via your package manager.${NC}"
			exit 1
		fi

		if [ $cppcheck_needs_verify -eq 1 ]; then
			# "Cppcheck 2.17.1" -> "2.17.1"
			# `|| true`: grep exits 1 on no match, which under `set -e`/pipefail
			# would abort the script before the explicit error below.
			cppcheck_installed=$(cppcheck --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+(\.[0-9]+)?' | head -1 || true)
			if [ -z "$cppcheck_installed" ]; then
				echo -e "${RED}✗ Could not determine cppcheck version${NC}"
				exit 1
			elif version_ge "$cppcheck_installed" "$CPPCHECK_MIN_VERSION"; then
				echo -e "${GREEN}✓ cppcheck v${cppcheck_installed} (>= v${CPPCHECK_MIN_VERSION})${NC}"
			else
				echo -e "${RED}✗ cppcheck v${cppcheck_installed} is older than the required v${CPPCHECK_MIN_VERSION}${NC}"
				echo -e "${RED}  Your distribution's package is too old; install a newer cppcheck from Homebrew or upstream.${NC}"
				exit 1
			fi
		fi
	fi # cppcheck

	if should_install "shellcheck"; then
		# Install shellcheck (shell script linter)
		echo -e "${BLUE}Installing shellcheck...${NC}"
		SHELLCHECK_VERSION=$(get_tool_version "shellcheck") || exit 1

		# Helper function for shellcheck binary installation
		install_shellcheck_binary() {
			local tmpdir
			tmpdir=$(mktemp -d)
			local os arch tar_url
			os=$(uname -s | tr '[:upper:]' '[:lower:]')
			arch=$(uname -m)
			case "$arch" in
			x86_64 | amd64) arch="x86_64" ;;
			aarch64 | arm64) arch="aarch64" ;;
			esac
			tar_url="https://github.com/koalaman/shellcheck/releases/download/v${SHELLCHECK_VERSION}/shellcheck-v${SHELLCHECK_VERSION}.${os}.${arch}.tar.xz"
			if download_with_retries "$tar_url" "$tmpdir/shellcheck.tar.xz" 3; then
				tar -xJf "$tmpdir/shellcheck.tar.xz" -C "$tmpdir"
				cp "$tmpdir/shellcheck-v${SHELLCHECK_VERSION}/shellcheck" "$BIN_DIR/shellcheck"
				chmod +x "$BIN_DIR/shellcheck"
				rm -rf "$tmpdir"
				return 0
			else
				rm -rf "$tmpdir"
				return 1
			fi
		}

		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install shellcheck v${SHELLCHECK_VERSION}"
		elif keep_installed shellcheck; then
			# Check if installed version meets minimum requirement
			installed_version=$(shellcheck --version 2>/dev/null | grep -oE 'version: [0-9]+\.[0-9]+\.[0-9]+' | cut -d' ' -f2)
			if [ -n "$installed_version" ]; then
				# Compare versions using portable version_ge function from utils.sh
				if version_ge "$installed_version" "$SHELLCHECK_VERSION"; then
					echo -e "${GREEN}✓ shellcheck v${installed_version} already installed (>= v${SHELLCHECK_VERSION})${NC}"
				else
					echo -e "${YELLOW}⚠ shellcheck v${installed_version} is older than required v${SHELLCHECK_VERSION}, upgrading...${NC}"
					if install_shellcheck_binary; then
						echo -e "${GREEN}✓ shellcheck upgraded to v${SHELLCHECK_VERSION}${NC}"
					else
						echo -e "${RED}✗ Failed to download shellcheck${NC}"
						exit 1
					fi
				fi
			else
				# Could not parse version, treat as not installed
				echo -e "${YELLOW}⚠ Could not determine shellcheck version, installing v${SHELLCHECK_VERSION}...${NC}"
				if install_shellcheck_binary; then
					echo -e "${GREEN}✓ shellcheck installed successfully${NC}"
				else
					echo -e "${RED}✗ Failed to download shellcheck${NC}"
					exit 1
				fi
			fi
		else
			if install_shellcheck_binary; then
				echo -e "${GREEN}✓ shellcheck installed successfully${NC}"
			else
				echo -e "${RED}✗ Failed to download shellcheck${NC}"
				exit 1
			fi
		fi
	fi # end shellcheck block

	if should_install "dotenv-linter"; then
		# Install dotenv-linter (.env file linter and fixer)
		echo -e "${BLUE}Installing dotenv-linter...${NC}"
		DOTENV_LINTER_VERSION=$(get_tool_version "dotenv-linter") || exit 1

		# Helper function for dotenv-linter binary installation
		install_dotenv_linter_binary() {
			local tmpdir
			tmpdir=$(mktemp -d)
			local os arch tar_url
			os=$(uname -s | tr '[:upper:]' '[:lower:]')
			arch=$(uname -m)
			# dotenv-linter uses aarch64 on linux but arm64 on darwin
			case "$os" in
			darwin)
				case "$arch" in
				x86_64 | amd64) arch="x86_64" ;;
				aarch64 | arm64) arch="arm64" ;;
				esac
				;;
			*)
				case "$arch" in
				x86_64 | amd64) arch="x86_64" ;;
				aarch64 | arm64) arch="aarch64" ;;
				esac
				;;
			esac
			tar_url="https://github.com/dotenv-linter/dotenv-linter/releases/download/v${DOTENV_LINTER_VERSION}/dotenv-linter-${os}-${arch}.tar.gz"
			if download_with_retries "$tar_url" "$tmpdir/dotenv-linter.tar.gz" 3; then
				tar -xzf "$tmpdir/dotenv-linter.tar.gz" -C "$tmpdir"
				cp "$tmpdir/dotenv-linter" "$BIN_DIR/dotenv-linter"
				chmod +x "$BIN_DIR/dotenv-linter"
				rm -rf "$tmpdir"
				return 0
			else
				rm -rf "$tmpdir"
				return 1
			fi
		}

		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install dotenv-linter v${DOTENV_LINTER_VERSION}"
		elif keep_installed dotenv-linter; then
			# Check if installed version meets minimum requirement
			installed_version=$(dotenv-linter --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1)
			if [ -n "$installed_version" ] && version_ge "$installed_version" "$DOTENV_LINTER_VERSION"; then
				echo -e "${GREEN}✓ dotenv-linter v${installed_version} already installed (>= v${DOTENV_LINTER_VERSION})${NC}"
			else
				echo -e "${YELLOW}⚠ Installing dotenv-linter v${DOTENV_LINTER_VERSION}...${NC}"
				if install_dotenv_linter_binary; then
					echo -e "${GREEN}✓ dotenv-linter installed successfully${NC}"
				else
					echo -e "${RED}✗ Failed to download dotenv-linter${NC}"
					exit 1
				fi
			fi
		else
			if install_dotenv_linter_binary; then
				echo -e "${GREEN}✓ dotenv-linter installed successfully${NC}"
			else
				echo -e "${RED}✗ Failed to download dotenv-linter${NC}"
				exit 1
			fi
		fi
	fi # end dotenv-linter block

	if should_install "oxlint"; then
		# Install oxlint via bun (JavaScript/TypeScript linting)
		echo -e "${BLUE}Installing oxlint...${NC}"

		# Ensure bun is available (should already be installed for prettier)
		if ! ensure_bun_installed; then
			exit 1
		fi

		OXLINT_VERSION=$(get_tool_version "oxlint") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install oxlint@${OXLINT_VERSION} globally via bun"
		elif bun add -g "oxlint@${OXLINT_VERSION}"; then
			echo -e "${GREEN}✓ oxlint@${OXLINT_VERSION} installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install oxlint${NC}"
			exit 1
		fi
	fi # oxlint

	if should_install "oxfmt"; then
		# Install oxfmt via bun (JavaScript/TypeScript formatting)
		echo -e "${BLUE}Installing oxfmt...${NC}"

		if ! ensure_bun_installed; then
			exit 1
		fi

		OXFMT_VERSION=$(get_tool_version "oxfmt") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install oxfmt@${OXFMT_VERSION} globally via bun"
		elif bun add -g "oxfmt@${OXFMT_VERSION}"; then
			echo -e "${GREEN}✓ oxfmt@${OXFMT_VERSION} installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install oxfmt${NC}"
			exit 1
		fi
	fi # oxfmt

	if should_install "stylelint"; then
		# Install stylelint via bun (CSS/SCSS/Less linting)
		echo -e "${BLUE}Installing stylelint...${NC}"

		if ! ensure_bun_installed; then
			exit 1
		fi

		STYLELINT_VERSION=$(get_tool_version "stylelint") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install stylelint@${STYLELINT_VERSION} globally via bun"
		elif bun add -g "stylelint@${STYLELINT_VERSION}"; then
			echo -e "${GREEN}✓ stylelint@${STYLELINT_VERSION} installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install stylelint${NC}"
			exit 1
		fi
	fi # stylelint

	if should_install "yamllint"; then
		# Install yamllint (Python package)
		echo -e "${BLUE}Installing yamllint...${NC}"
		YAMLLINT_VERSION=$(get_tool_version "yamllint") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install yamllint==${YAMLLINT_VERSION}"
		elif install_python_package "yamllint" "$YAMLLINT_VERSION"; then
			echo -e "${GREEN}✓ yamllint installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install yamllint${NC}"
			exit 1
		fi
	fi # yamllint

	if should_install "pydoclint"; then
		# Install pydoclint (Python docstring linter)
		echo -e "${BLUE}Installing pydoclint...${NC}"
		PYDOCLINT_VERSION=$(get_tool_version "pydoclint") || exit 1

		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install pydoclint==${PYDOCLINT_VERSION}"
		elif install_python_package "pydoclint" "$PYDOCLINT_VERSION"; then
			echo -e "${GREEN}✓ pydoclint installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install pydoclint${NC}"
			exit 1
		fi
	fi # pydoclint

	if should_install "pylint"; then
		# Install pylint (Python static analyser; duplicate-code checker)
		echo -e "${BLUE}Installing pylint...${NC}"
		PYLINT_VERSION=$(get_tool_version "pylint") || exit 1

		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install pylint==${PYLINT_VERSION}"
		elif install_python_package "pylint" "$PYLINT_VERSION"; then
			echo -e "${GREEN}✓ pylint installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install pylint${NC}"
			exit 1
		fi
	fi # pylint

	if should_install "sqlfluff"; then
		# Install sqlfluff (SQL linter and formatter)
		echo -e "${BLUE}Installing sqlfluff...${NC}"
		SQLFLUFF_VERSION=$(get_tool_version "sqlfluff") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install sqlfluff==${SQLFLUFF_VERSION}"
		elif install_python_package "sqlfluff" "$SQLFLUFF_VERSION"; then
			echo -e "${GREEN}✓ sqlfluff installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install sqlfluff${NC}"
			exit 1
		fi
	fi # sqlfluff

	if should_install "taplo"; then
		# Install taplo (TOML linter and formatter)
		echo -e "${BLUE}Installing taplo...${NC}"
		TAPLO_VERSION=$(get_tool_version "taplo") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install taplo v${TAPLO_VERSION}"
		elif keep_installed taplo; then
			echo -e "${GREEN}✓ taplo already installed${NC}"
		else
			taplo_installed=false
			tmpdir=$(mktemp -d)
			os=$(uname -s | tr '[:upper:]' '[:lower:]')
			arch=$(uname -m)
			case "$arch" in
			x86_64 | amd64) arch="x86_64" ;;
			aarch64 | arm64) arch="aarch64" ;;
			esac
			# taplo releases use format: taplo-{os}-{arch}.gz (changed from taplo-full- in v0.9+)
			gz_url="https://github.com/tamasfe/taplo/releases/download/${TAPLO_VERSION}/taplo-${os}-${arch}.gz"
			# Check if GitHub release exists before attempting download
			if curl -sfIL "$gz_url" >/dev/null 2>&1; then
				if download_with_retries "$gz_url" "$tmpdir/taplo.gz" 3; then
					# Require checksum verification before installing
					checksum_url="${gz_url}.sha256"
					checksum_ok=false
					if download_with_retries "$checksum_url" "$tmpdir/taplo.gz.sha256" 3; then
						echo -e "${BLUE}Verifying checksum for taplo...${NC}"
						expected=$(awk '{print $1}' "$tmpdir/taplo.gz.sha256" | head -n1)
						if command -v sha256sum >/dev/null 2>&1; then
							actual=$(sha256sum "$tmpdir/taplo.gz" | awk '{print $1}')
						elif command -v shasum >/dev/null 2>&1; then
							actual=$(shasum -a 256 "$tmpdir/taplo.gz" | awk '{print $1}')
						else
							echo -e "${RED}✗ No sha256sum or shasum available for checksum verification${NC}"
						fi
						if [ "$expected" = "$actual" ]; then
							echo -e "${GREEN}✓ Checksum verified${NC}"
							checksum_ok=true
						else
							echo -e "${RED}✗ Checksum mismatch for taplo (expected: $expected, got: $actual)${NC}"
						fi
						rm -f "$tmpdir/taplo.gz.sha256" || true
					else
						echo -e "${RED}✗ Failed to download checksum file for taplo${NC}"
					fi
					# Only install if checksum verification passed
					if [ "$checksum_ok" = true ]; then
						gunzip -c "$tmpdir/taplo.gz" >"$BIN_DIR/taplo"
						chmod +x "$BIN_DIR/taplo"
						echo -e "${GREEN}✓ taplo installed successfully${NC}"
						taplo_installed=true
					fi
				fi
			else
				echo -e "${YELLOW}⚠ GitHub release for taplo v${TAPLO_VERSION} not available${NC}"
			fi
			rm -rf "$tmpdir"

			# Fallback to cargo if binary download failed
			if [ "$taplo_installed" = false ]; then
				echo -e "${BLUE}Attempting fallback installation via cargo...${NC}"
				if command -v cargo &>/dev/null; then
					echo -e "${BLUE}Installing taplo via cargo...${NC}"
					if cargo install taplo-cli --locked --version "$TAPLO_VERSION"; then
						# Derive cargo bin directory from CARGO_HOME or default
						cargo_bin="${CARGO_HOME:-$HOME/.cargo}/bin"
						# Check for executable taplo in cargo bin, fall back to PATH
						if [ -x "$cargo_bin/taplo" ]; then
							cp "$cargo_bin/taplo" "$BIN_DIR/taplo"
							chmod +x "$BIN_DIR/taplo"
							echo -e "${GREEN}✓ taplo installed via cargo${NC}"
							taplo_installed=true
						elif command -v taplo &>/dev/null; then
							echo -e "${GREEN}✓ taplo installed via cargo (found on PATH)${NC}"
							taplo_installed=true
						fi
					fi
				fi
			fi

			if [ "$taplo_installed" = false ]; then
				echo -e "${RED}✗ Failed to install taplo${NC}"
				exit 1
			fi
		fi
	fi # taplo

	if should_install "tsc"; then
		# Install typescript via bun (TypeScript compiler)
		echo -e "${BLUE}Installing typescript...${NC}"

		if ! ensure_bun_installed; then
			exit 1
		fi

		TYPESCRIPT_VERSION=$(get_tool_version "typescript") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install typescript@${TYPESCRIPT_VERSION} globally via bun"
		elif bun add -g "typescript@${TYPESCRIPT_VERSION}"; then
			echo -e "${GREEN}✓ typescript@${TYPESCRIPT_VERSION} installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install typescript${NC}"
			exit 1
		fi
	fi # tsc

	if should_install "astro"; then
		# Install astro and @astrojs/check via bun (Astro type checking)
		echo -e "${BLUE}Installing astro and @astrojs/check...${NC}"

		if ! ensure_bun_installed; then
			exit 1
		fi

		ASTRO_VERSION=$(get_tool_version "astro") || exit 1
		ASTRO_CHECK_VERSION=$(get_tool_version "@astrojs/check") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install astro@${ASTRO_VERSION} and @astrojs/check@${ASTRO_CHECK_VERSION} globally via bun"
		elif bun add -g "astro@${ASTRO_VERSION}" "@astrojs/check@${ASTRO_CHECK_VERSION}"; then
			echo -e "${GREEN}✓ astro@${ASTRO_VERSION} and @astrojs/check@${ASTRO_CHECK_VERSION} installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install astro and @astrojs/check${NC}"
			exit 1
		fi
	fi # astro

	if should_install "svelte-check"; then
		# Install svelte-check via bun (Svelte type checking)
		echo -e "${BLUE}Installing svelte-check...${NC}"

		if ! ensure_bun_installed; then
			exit 1
		fi

		SVELTE_CHECK_VERSION=$(get_tool_version "svelte-check") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install svelte-check@${SVELTE_CHECK_VERSION} globally via bun"
		elif bun add -g "svelte-check@${SVELTE_CHECK_VERSION}"; then
			echo -e "${GREEN}✓ svelte-check@${SVELTE_CHECK_VERSION} installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install svelte-check${NC}"
			exit 1
		fi
	fi # svelte-check

	if should_install "vue-tsc"; then
		# Install vue-tsc via bun (Vue TypeScript type checking)
		echo -e "${BLUE}Installing vue-tsc...${NC}"

		if ! ensure_bun_installed; then
			exit 1
		fi

		VUE_TSC_VERSION=$(get_tool_version "vue-tsc") || exit 1
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would install vue-tsc@${VUE_TSC_VERSION} globally via bun"
		elif bun add -g "vue-tsc@${VUE_TSC_VERSION}"; then
			echo -e "${GREEN}✓ vue-tsc@${VUE_TSC_VERSION} installed successfully${NC}"
		else
			echo -e "${RED}✗ Failed to install vue-tsc${NC}"
			exit 1
		fi

	fi # vue-tsc

	echo ""
	echo -e "${GREEN}=== Installation Complete! ===${NC}"
	echo ""
	# Build summary of installed tools (only show requested tools when --tools is set)
	declare -A TOOL_DESCRIPTIONS=(
		["actionlint"]="GitHub Actions linting"
		["astro"]="Astro type checking"
		["bandit"]="Python security checks"
		["buf"]="Protocol Buffer linting and formatting"
		["black"]="Python formatting"
		["cargo-audit"]="Rust dependency vulnerability scanning"
		["cargo-deny"]="Rust dependency license/advisory checking"
		["checkov"]="Terraform Infrastructure-as-Code security scanning"
		["clippy"]="Rust linting"
		["cppcheck"]="C/C++ static analysis"
		["dotenv-linter"]=".env file linting and fixing"
		["gitleaks"]="Secret detection"
		["golangci-lint"]="Go meta-linter (requires the Go toolchain)"
		["hadolint"]="Docker linting"
		["import-linter"]="Python import-contract checking"
		["markdownlint"]="Markdown linting"
		["mypy"]="Python type checking"
		["osv-scanner"]="Multi-ecosystem vulnerability scanning"
		["oxfmt"]="JavaScript/TypeScript formatting"
		["oxlint"]="JavaScript/TypeScript linting"
		["pip-audit"]="Python dependency vulnerability scanning"
		["prettier"]="JavaScript/JSON formatting"
		["pydoclint"]="Python docstring validation"
		["pylint"]="Python static analysis (duplicate-code)"
		["ruff"]="Python linting and formatting"
		["rustfmt"]="Rust formatting"
		["semgrep"]="Security scanning"
		["shellcheck"]="Shell script linting"
		["shfmt"]="Shell script formatting"
		["spectral"]="OpenAPI/AsyncAPI/JSON Schema linting"
		["sqlfluff"]="SQL linting and formatting"
		["stylelint"]="CSS/SCSS/Less linting"
		["svelte-check"]="Svelte type checking"
		["taplo"]="TOML linting and formatting"
		["trivy"]="Vulnerability, misconfiguration, secret and license scanning"
		["trufflehog"]="Secret detection with verification"
		["tsc"]="TypeScript type checking"
		["typos"]="Source-code spell checking"
		["vue-tsc"]="Vue TypeScript type checking"
		["yamllint"]="YAML linting"
	)
	echo -e "${YELLOW}Installed tools:${NC}"
	for tool in $(echo "${!TOOL_DESCRIPTIONS[@]}" | tr ' ' '\n' | sort); do
		if should_install "$tool"; then
			echo "  - ${tool} (${TOOL_DESCRIPTIONS[$tool]})"
		fi
	done
	echo ""

	# Verify installations
	echo -e "${YELLOW}Verifying installations...${NC}"

	tools_to_verify=("actionlint" "astro" "bandit" "black" "buf" "cargo-audit" "cargo-deny" "checkov" "clippy" "commitlint" "cppcheck" "dotenv-linter" "gitleaks" "golangci-lint" "hadolint" "html-validate" "lint-imports" "markdownlint-cli2" "mypy" "osv-scanner" "oxfmt" "oxlint" "pip-audit" "prettier" "pydoclint" "pylint" "ruff" "rustfmt" "semgrep" "shellcheck" "shfmt" "spectral" "sqlfluff" "stylelint" "svelte-check" "taplo" "trivy" "trufflehog" "tsc" "typos" "vale" "vue-tsc" "yamllint")

	# Filter verification list when --tools is set.
	# Map aliases so e.g. --tools markdownlint verifies markdownlint-cli2.
	if [[ -n "$TOOL_FILTER" ]]; then
		filtered=()
		for tool in "${tools_to_verify[@]}"; do
			if should_install "$tool"; then
				filtered+=("$tool")
			# markdownlint alias → markdownlint-cli2 verification
			elif [[ "$tool" == "markdownlint-cli2" ]] && should_install "markdownlint"; then
				filtered+=("$tool")
			# import-linter alias → lint-imports verification
			elif [[ "$tool" == "lint-imports" ]] && should_install "import-linter"; then
				filtered+=("$tool")
			fi
		done
		tools_to_verify=("${filtered[@]}")
	fi

	for tool in "${tools_to_verify[@]}"; do
		# Dry-run simulates the entire installer, including verification. A real
		# PATH probe here would falsely report every not-yet-installed tool.
		if [ $DRY_RUN -eq 1 ]; then
			log_info "[DRY-RUN] Would verify $tool is available"
			continue
		fi
		if [ "$tool" = "clippy" ]; then
			# Clippy is invoked through cargo
			if command -v cargo &>/dev/null && cargo clippy --version &>/dev/null; then
				version=$(cargo clippy --version 2>/dev/null || echo "installed")
				echo -e "${GREEN}✓ clippy: $version${NC}"
			else
				echo -e "${RED}✗ clippy: not found (requires cargo)${NC}"
			fi
		elif [ "$tool" = "rustfmt" ]; then
			# Rustfmt is a rustup component
			if command -v rustfmt &>/dev/null; then
				version=$(rustfmt --version 2>/dev/null || echo "installed")
				echo -e "${GREEN}✓ rustfmt: $version${NC}"
			else
				echo -e "${RED}✗ rustfmt: not found (requires rustup component add rustfmt)${NC}"
			fi
		elif [ "$tool" = "vue-tsc" ] && command -v vue-tsc &>/dev/null; then
			# vue-tsc --version prints TypeScript's version, not vue-tsc's
			# (#3758); its own version is checked from package.json below.
			echo -e "${GREEN}✓ vue-tsc: installed${NC}"
		elif [ "$tool" = "markdownlint-cli2" ] && command -v "$tool" &>/dev/null; then
			# It lints --version as a glob; its help starts with the version (#3974).
			echo -e "${GREEN}✓ $tool: $("$tool" --help | head -n 1)${NC}"
		elif command -v "$tool" &>/dev/null; then
			version=$("$tool" --version 2>/dev/null || echo "installed")
			echo -e "${GREEN}✓ $tool: $version${NC}"
		else
			echo -e "${RED}✗ $tool: not found in PATH${NC}"
		fi
	done

	# A --tools run (lintro install, the image's per-tool steps) ends with
	# the version check; a full run keeps the availability report above.
	if [[ -n "$TOOL_FILTER" ]]; then
		check_installed_versions ${tools_to_verify[@]+"${tools_to_verify[@]}"}
	fi

	if [ "$INSTALL_MODE" != "--docker" ] && [ "$INSTALL_MODE" != "docker" ]; then
		echo ""
		echo -e "${YELLOW}Local installation notes:${NC}"
		echo "  - Make sure $BIN_DIR is in your PATH"
		echo "  - Run 'uv sync --dev' to install Python dependencies"
		echo "  - Use './scripts/local/local-lintro.sh' or 'uv run lintro' to run lintro"
	fi
}

# Run main function
main "$@"
