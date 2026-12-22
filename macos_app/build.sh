#!/bin/bash
#
# Keyhac macOS App Bundle Build Script
#
# This script compiles the Objective-C launcher and creates a complete
# macOS application bundle for Keyhac with embedded Python interpreter.
#

set -e  # Exit on error

# ============================================================================
# Helper Functions
# ============================================================================

log_info() {
    echo "[INFO] $1"
}

log_warning() {
    echo "[WARNING] $1"
}

log_error() {
    echo "[ERROR] $1" >&2
}

log_success() {
    echo "[SUCCESS] $1"
}

# Oldest macOS a Mach-O file declares it can run on, across all its slices.
# Modern binaries say so in LC_BUILD_VERSION ("minos"), older ones in
# LC_VERSION_MIN_MACOSX ("version"); -show-build prints both, alongside a
# "version" line of its own for the linker that produced the file, which is why
# the fields are read per load command rather than grepped for.
macho_min_os() {
    vtool -show-build "$1" 2>/dev/null | awk '
        /cmd LC_BUILD_VERSION/      { build = 1; vmin = 0; next }
        /cmd LC_VERSION_MIN_MACOSX/ { vmin = 1; build = 0; next }
        build && $1 == "minos"      { print $2; build = 0 }
        vmin  && $1 == "version"    { print $2; vmin = 0 }
    ' | sort -V | tail -1
}

# True when macOS version $1 is newer than $2.
version_gt() {
    [ "$1" != "$2" ] && [ "$(printf '%s\n%s\n' "$1" "$2" | sort -V | tail -1)" = "$1" ]
}

# Every Mach-O file under $1, one path per line, found by content rather than
# by name or mode: a check that only looks where binaries are expected to be
# is one a binary somewhere else walks past. Symlinks are skipped, so each
# file is listed once.
bundle_machos() {
    find "$1" -type f -print0 \
        | xargs -0 file --no-pad -F $'\t' 2>/dev/null \
        | awk -F'\t' '$2 ~ /^ Mach-O/ { print $1 }'
}

# Compile every .py under $2 to bytecode with interpreter $1, or stop the build.
#
# The bundle is signed, so whatever Python has to compile at run time it writes
# into the signed bundle and breaks the seal (`codesign --verify` then fails on
# every installed copy). Two things made that happen to every release up to
# 2.5.0, and XeFM 1.8.0 alike. First, a failed compile was only a warning.
# Second, the default timestamp mode validates a .pyc against its source's
# mtime, and the copies that carry the bundle from here to /Applications -
# create_dmg.sh's and `make install-macos-dmg`'s `cp -R` - do not keep mtimes,
# so bytecode that was complete at build time was stale once installed.
# unchecked-hash bytecode is used without looking at the source at all, which
# is right for files nobody may edit without breaking the signature anyway; -f
# replaces whatever timestamp-mode .pyc a copied tree brought along.
compile_bytecode() {
    if ! "$1" -m compileall -q -f --invalidation-mode unchecked-hash "$2"; then
        log_error "Bytecode compilation failed under $2"
        exit 1
    fi
    log_info "  Compiled $(find "$2" -name "*.pyc" | wc -l | tr -d ' ') .pyc files under ${2#${APP_BUNDLE}/}"
}

# ============================================================================
# Build Configuration
# ============================================================================

# Determine project root (parent of macos_app directory)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Build paths
BUILD_DIR="${SCRIPT_DIR}/build"
APP_NAME="Keyhac"
APP_BUNDLE="${BUILD_DIR}/${APP_NAME}.app"

# Source paths
SRC_DIR="${SCRIPT_DIR}/src"
RESOURCES_DIR="${SCRIPT_DIR}/resources"

# Python configuration - detect from .venv
VENV_PYTHON="${PROJECT_ROOT}/.venv/bin/python3"
if [ ! -f "${VENV_PYTHON}" ]; then
    log_error "Virtual environment not found at ${PROJECT_ROOT}/.venv"
    log_error "Please create a virtual environment: python3 -m venv .venv"
    exit 1
fi

# Get Python version and paths from venv
PYTHON_VERSION=$("${VENV_PYTHON}" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
PYTHON_BASE_PREFIX=$("${VENV_PYTHON}" -c "import sys; print(sys.base_prefix)")
# The free-threaded build carries its ABI flag ("t") in every name that is
# per-ABI: lib/python3.15t/, bin/python3.15t, include/python3.15t,
# config-3.15t-darwin, libpython3.15t.dylib. PY_LIBVER is that name's version
# part, and equals PYTHON_VERSION for a regular build.
PY_ABIFLAGS=$("${VENV_PYTHON}" -c "import sys; print(sys.abiflags)")
PY_LIBVER="${PYTHON_VERSION}${PY_ABIFLAGS}"
PY_GIL_DISABLED=$("${VENV_PYTHON}" -c "import sysconfig; print(int(bool(sysconfig.get_config_var('Py_GIL_DISABLED'))))")
# python.org installs the free-threaded build as a framework of its own,
# PythonT.framework, whose dylib is PythonT. The bundle embeds it under that
# same name (the launcher is told which, see KEYHAC_PYTHON_FRAMEWORK below);
# a standalone (non-framework) Python is embedded as Python.framework.
PY_FW=$("${VENV_PYTHON}" -c "import sysconfig; print(sysconfig.get_config_var('PYTHONFRAMEWORK') or 'Python')")
PYTHON_SITE_PACKAGES="${PROJECT_ROOT}/.venv/lib/python${PY_LIBVER}/site-packages"

# The app ships the free-threaded interpreter (GIL off), as the Windows app
# does and as XeFM's apps do. A regular venv would build a bundle with the GIL
# back on and nothing saying so, so refuse it. ALLOW_GIL_PYTHON=1 overrides
# this for a local comparison build.
if [ "${PY_GIL_DISABLED}" != "1" ]; then
    if [ "${ALLOW_GIL_PYTHON:-0}" != "1" ]; then
        log_error "The .venv is a regular (GIL) Python ${PYTHON_VERSION}; the macOS app ships the free-threaded build."
        log_error "Install python.org's ${PYTHON_VERSION} with the 'Free-threaded Python' option and recreate the venv:"
        log_error "  make clean-venv && make venv"
        log_error "(ALLOW_GIL_PYTHON=1 overrides this for a local build.)"
        exit 1
    fi
    log_warning "Building on a regular (GIL) Python (ALLOW_GIL_PYTHON=1)"
fi

log_info "Detected Python ${PY_LIBVER} from venv (framework ${PY_FW}.framework, free-threaded: ${PY_GIL_DISABLED})"
log_info "Python base: ${PYTHON_BASE_PREFIX}"
log_info "Site packages: ${PYTHON_SITE_PACKAGES}"

# Check if using Python.framework or standard Python installation
# Python.framework can be in /Library/Frameworks (python.org) or /opt/homebrew (Homebrew)
if [[ "${PYTHON_BASE_PREFIX}" == *"/${PY_FW}.framework/Versions/"* ]]; then
    # Python.framework installation (python.org or Homebrew)
    # Extract framework root by removing /Versions/X.Y suffix
    PYTHON_FRAMEWORK="${PYTHON_BASE_PREFIX%/Versions/*}"
    USE_FRAMEWORK=true
    log_info "Using ${PY_FW}.framework installation"
    log_info "Framework root: ${PYTHON_FRAMEWORK}"
else
    # Standard Python installation (mise, pyenv, system Python)
    PYTHON_FRAMEWORK="${PYTHON_BASE_PREFIX}"
    USE_FRAMEWORK=false
    log_info "Using standard Python installation"
fi

# Compiler settings
CC="clang"
CFLAGS="-framework Cocoa"

# Oldest macOS the bundle is built to run on. Without this clang targets the
# machine doing the build, so the floor silently followed whoever ran the
# release: 2.5.0 was built on macOS 27 and refused to launch on macOS 26 with
# "You can't use this version of the application with this version of macOS",
# while Info.plist still claimed 11.0. XeFM hit and fixed the same thing first
# (its issue #455); the fix had not been carried over. 12.0 is the oldest
# macOS anyone has run Keyhac on (#270, in a VM; Apple silicon virtualizes 12
# and later only, so 11 was never run). python.org's framework and every
# bundled wheel already go lower. Step 5
# measures the finished bundle against it and fails the build if anything sits
# higher, so the floor cannot drift again without someone deciding it should.
MACOS_MIN_VERSION="12.0"
CFLAGS="${CFLAGS} -mmacosx-version-min=${MACOS_MIN_VERSION}"

# Configure compiler flags based on Python installation type
if [ "$USE_FRAMEWORK" = true ]; then
    # Python.framework style
    CFLAGS="${CFLAGS} -F${PYTHON_FRAMEWORK}/Versions/${PYTHON_VERSION}"
    CFLAGS="${CFLAGS} -I${PYTHON_FRAMEWORK}/Versions/${PYTHON_VERSION}/include/python${PY_LIBVER}"
    CFLAGS="${CFLAGS} -L${PYTHON_FRAMEWORK}/Versions/${PYTHON_VERSION}/lib"
else
    # Standard Python style
    CFLAGS="${CFLAGS} -I${PYTHON_BASE_PREFIX}/include/python${PY_LIBVER}"
    CFLAGS="${CFLAGS} -L${PYTHON_BASE_PREFIX}/lib"
fi

CFLAGS="${CFLAGS} -lpython${PY_LIBVER}"
# The launcher finds the embedded runtime under Contents/Frameworks by this name.
CFLAGS="${CFLAGS} -DKEYHAC_PYTHON_FRAMEWORK=\"${PY_FW}.framework\""
LDFLAGS="-rpath @executable_path/../Frameworks"

# Local signing configuration (optional, gitignored). CODESIGN_IDENTITY and
# NOTARY_PROFILE are both non-secret (the certificate's private key and the
# notary app-specific password live in the macOS keychain), so they can be kept
# in macos_app/signing.env to avoid re-exporting them every session. Copy
# signing.env.example to signing.env to start. Values already set in the
# environment take precedence over the file.
SIGNING_ENV_FILE="${SCRIPT_DIR}/signing.env"
if [ -f "${SIGNING_ENV_FILE}" ]; then
    log_info "Loading signing config from ${SIGNING_ENV_FILE}"
    _env_codesign="${CODESIGN_IDENTITY:-}"
    _env_notary="${NOTARY_PROFILE:-}"
    # shellcheck source=/dev/null
    . "${SIGNING_ENV_FILE}"
    [ -n "${_env_codesign}" ] && CODESIGN_IDENTITY="${_env_codesign}"
    [ -n "${_env_notary}" ] && NOTARY_PROFILE="${_env_notary}"
fi

# Code signing (optional). Set to a "Developer ID Application" identity to sign
# the bundle for distribution, e.g.
#   CODESIGN_IDENTITY="Developer ID Application: Your Name (TEAMID)"
# List the identities in your keychain with: security find-identity -v -p codesigning
CODESIGN_IDENTITY="${CODESIGN_IDENTITY:-}"

# Notarization (optional; requires CODESIGN_IDENTITY). Set to the name of a
# notarytool keychain profile to submit the signed .app to Apple's notary
# service and staple the ticket. Create the profile once with:
#   xcrun notarytool store-credentials "Keyhac-Notary" \
#       --apple-id you@example.com --team-id TEAMID --password <app-specific-pw>
# then build with: NOTARY_PROFILE="Keyhac-Notary"
NOTARY_PROFILE="${NOTARY_PROFILE:-}"

# Version number (can be overridden by environment variable). Defaults to the
# single source of truth: keyhac/__init__.py's __version__ literal (same string
# the Windows build reads), so the bundle version never drifts from --version.
if [ -z "${VERSION:-}" ]; then
    VERSION="$(sed -nE 's/^__version__[[:space:]]*=[[:space:]]*"([^"]+)".*/\1/p' "${PROJECT_ROOT}/keyhac/__init__.py" | head -1)"
    VERSION="${VERSION:-0.0.0}"
fi

# ============================================================================
# Build Script Entry Point
# ============================================================================

log_info "Starting Keyhac macOS app bundle build..."
log_info "Project root: ${PROJECT_ROOT}"
log_info "Build directory: ${BUILD_DIR}"
log_info "Python version: ${PY_LIBVER}"

# ============================================================================
# Step 1: Compile Objective-C Source Files
# ============================================================================

log_info "Step 1: Compiling Objective-C source files..."

# Create build directory if it doesn't exist
mkdir -p "${BUILD_DIR}"

# Compile main.m and KeyhacAppDelegate.m
SOURCES="${SRC_DIR}/main.m ${SRC_DIR}/KeyhacAppDelegate.m"
OUTPUT_EXECUTABLE="${BUILD_DIR}/${APP_NAME}"

log_info "Compiling: ${SOURCES}"
log_info "Output: ${OUTPUT_EXECUTABLE}"

if ! ${CC} ${CFLAGS} ${LDFLAGS} -o "${OUTPUT_EXECUTABLE}" ${SOURCES}; then
    log_error "Compilation failed"
    exit 1
fi

log_success "Compilation completed successfully"

# ============================================================================
# Step 2: Create Bundle Structure
# ============================================================================

log_info "Step 2: Creating bundle structure..."

# Create bundle directories
CONTENTS_DIR="${APP_BUNDLE}/Contents"
MACOS_DIR="${CONTENTS_DIR}/MacOS"
RESOURCES_DIR_BUNDLE="${CONTENTS_DIR}/Resources"
FRAMEWORKS_DIR="${CONTENTS_DIR}/Frameworks"

# Start from an empty bundle. Every step below copies in what it needs but only
# a few remove anything, so whatever a previous build left behind was signed
# and shipped with the rest: 2.5.0 carried Homebrew dylibs in
# lib-dynload/.dylibs from the days the build used Homebrew's Python (four of
# them built for macOS 26, referenced by nothing) and cpython-313 extensions in
# python_packages. A release must not depend on what the build tree held.
if [ -d "${APP_BUNDLE}" ]; then
    log_info "Removing the previous bundle at ${APP_BUNDLE}"
    rm -rf "${APP_BUNDLE}"
fi

mkdir -p "${MACOS_DIR}"
mkdir -p "${RESOURCES_DIR_BUNDLE}"
mkdir -p "${FRAMEWORKS_DIR}"

log_success "Bundle directories created"

# Copy executable to MacOS directory
log_info "Copying executable to bundle..."
cp "${OUTPUT_EXECUTABLE}" "${MACOS_DIR}/${APP_NAME}"
chmod +x "${MACOS_DIR}/${APP_NAME}"

log_success "Executable copied and permissions set"

# ============================================================================
# Step 3: Copy Resources
# ============================================================================

log_info "Step 3: Copying resources..."

# Copy Keyhac Python source.
# keyhac/ from this tree, and desktop_io/, the desktop layer it is built on,
# from wherever the venv imports it: a DESKTOP_IO_DIR checkout installed
# editable, or the release from PyPI. Both land at the Resources root and
# Resources/ goes on sys.path — the launcher then imports "keyhac.main" directly.
log_info "Copying Keyhac Python source"
DESKTOP_IO_SRC=$("${VENV_PYTHON}" -c "import desktop_io, os; print(os.path.dirname(os.path.abspath(desktop_io.__file__)))" 2>/dev/null)
if [ -z "${DESKTOP_IO_SRC}" ] || [ ! -d "${DESKTOP_IO_SRC}" ]; then
    log_error "desktop-io not importable from the venv (resolved source: '${DESKTOP_IO_SRC}')."
    log_error "Install it first: make install-desktop-io"
    exit 1
fi
rm -rf "${RESOURCES_DIR_BUNDLE:?}/keyhac" "${RESOURCES_DIR_BUNDLE:?}/desktop_io"
cp -R "${PROJECT_ROOT}/keyhac" "${RESOURCES_DIR_BUNDLE}/keyhac"
cp -R "${DESKTOP_IO_SRC}" "${RESOURCES_DIR_BUNDLE}/desktop_io"
log_info "  Copied desktop-io from ${DESKTOP_IO_SRC}"
# The working tree's caches hold bytecode for whatever Pythons ran the tests
# (2.5.0 shipped cpython-313 files); compiled fresh below.
find "${RESOURCES_DIR_BUNDLE}/keyhac" "${RESOURCES_DIR_BUNDLE}/desktop_io" -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true

log_info "Pre-compiling Keyhac Python files..."
compile_bytecode "${VENV_PYTHON}" "${RESOURCES_DIR_BUNDLE}/keyhac"
compile_bytecode "${VENV_PYTHON}" "${RESOURCES_DIR_BUNDLE}/desktop_io"

# The MCP stdio bridge, as a console script.
#
# `pip install keyhac` generates a `keyhac-mcp-bridge` executable from
# pyproject's [project.scripts]. This bundle copies sources next to an embedded
# Python instead of pip-installing, so nothing generates one - and a .app user
# then has no command to hand an MCP client that can only spawn a subprocess,
# which is every stdio-only client including Claude Desktop. Write it by hand.
#
# It resolves its own location rather than hardcoding /Applications: the bundle
# is routinely run from this build tree and from a mounted DMG, and a wrapper
# that only works once installed is one that fails exactly when it is being
# tested. Must land before Step 6 so the signature seals it.
log_info "Writing keyhac-mcp-bridge console script..."
BRIDGE_BIN_DIR="${RESOURCES_DIR_BUNDLE}/bin"
mkdir -p "${BRIDGE_BIN_DIR}"
cat > "${BRIDGE_BIN_DIR}/keyhac-mcp-bridge" <<'BRIDGE_EOF'
#!/bin/sh
# stdio -> HTTP shim for MCP clients that can only spawn a subprocess.
#
# Generated by macos_app/build.sh - the equivalent of the console script
# `pip install keyhac` creates. Takes no arguments of its own; a --config for a
# non-default config.py is forwarded through.
here=$(cd -- "$(dirname -- "$0")" && pwd)
resources=$(dirname -- "${here}")
contents=$(dirname -- "${resources}")
# Python.framework, or PythonT.framework for the free-threaded build.
versions=$(ls -d "${contents}/Frameworks/"Python*.framework/Versions 2>/dev/null | head -1)

python="${versions}/Current/bin/python3"
if [ ! -x "${python}" ]; then
    # The standard-Python embed path creates Versions/<ver> with no Current
    # symlink, so fall back to whichever single version is there.
    python=$(ls -1 "${versions}"/*/bin/python3 2>/dev/null | head -1) || true
fi
if [ ! -x "${python}" ]; then
    echo "keyhac-mcp-bridge: no embedded Python under ${versions}" >&2
    exit 1
fi

# Same two entries the launcher puts on sys.path (KeyhacAppDelegate.m): the
# package root, plus the collected third-party deps.
PYTHONPATH="${resources}:${resources}/python_packages"
export PYTHONPATH
# -B: write no bytecode into the signed bundle, as the launcher does.
exec "${python}" -B -m keyhac.mcp.bridge "$@"
BRIDGE_EOF
chmod +x "${BRIDGE_BIN_DIR}/keyhac-mcp-bridge"
log_info "  Resources/bin/keyhac-mcp-bridge"

# Copy PuiKit library.
# PuiKit is a pure-Python package (its macOS
# GUI backend renders through PyObjC/Quartz - there is no compiled extension to
# bundle) installed editable into the venv from a sibling checkout. Resolve its
# real source directory from the venv interpreter so this works regardless of
# where the checkout lives (honours any PUIKIT_DIR override used at install).
log_info "Copying PuiKit library..."
PUIKIT_DEST="${RESOURCES_DIR_BUNDLE}/puikit"
PUIKIT_SRC=$("${VENV_PYTHON}" -c "import puikit, os; print(os.path.dirname(os.path.abspath(puikit.__file__)))" 2>/dev/null)

if [ -z "${PUIKIT_SRC}" ] || [ ! -d "${PUIKIT_SRC}" ]; then
    log_error "PuiKit not importable from the venv (resolved source: '${PUIKIT_SRC}')."
    log_error "Install it first: make install-puikit"
    exit 1
fi

# The GUI backend defaults to a bundled Noto Sans + Noto Sans Mono pair
# (puikit/fonts/), registered with Core Text at runtime so the app renders the
# same on any Mac without the fonts installed. Those files are large,
# OFL-licensed binaries kept out of git and fetched on demand, so an editable
# PuiKit checkout may not have them yet. Fetch them into the source tree before
# copying so the bundle ships them; the fetch is idempotent (skips files already
# present) and stdlib-only. Fall back to the OS fonts is only acceptable as a
# runtime safety net, not for a distributed build, so a missing font is a hard
# error below rather than a silent OS-font substitution in the DMG.
FETCH_FONTS="$(dirname "${PUIKIT_SRC}")/scripts/fetch_fonts.py"
if [ -f "${FETCH_FONTS}" ]; then
    log_info "Ensuring bundled Noto fonts are present..."
    if ! "${VENV_PYTHON}" "${FETCH_FONTS}"; then
        log_warning "Font fetch failed (offline?); relying on any fonts already in the checkout"
    fi
else
    log_info "  PuiKit font-fetch script not found; relying on installed fonts"
fi

# Copy the whole package, then drop caches (compiled fresh below).
rm -rf "${PUIKIT_DEST}"
cp -R "${PUIKIT_SRC}" "${PUIKIT_DEST}"
find "${PUIKIT_DEST}" -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
log_info "  Copied PuiKit from ${PUIKIT_SRC}"

# Verify the bundled default fonts made it into the app. Shipping a DMG that
# silently falls back to the OS UI font is exactly the regression this guards
# against, so fail the build (loudly, with the fix) rather than ship it.
FONTS_DEST="${PUIKIT_DEST}/fonts"
MISSING_FONTS=""
# The CJK pair is required too: Keyhac's console/chooser must render Japanese.
for f in NotoSans-Regular.ttf NotoSans-Bold.ttf NotoSansMono-Regular.ttf NotoSansMono-Bold.ttf \
         NotoSansCJKjp-Regular.otf NotoSansMonoCJKjp-Regular.otf; do
    [ -f "${FONTS_DEST}/${f}" ] || MISSING_FONTS="${MISSING_FONTS} ${f}"
done
if [ -n "${MISSING_FONTS}" ]; then
    log_error "Bundled Noto fonts missing from ${FONTS_DEST}:${MISSING_FONTS}"
    log_error "The app would fall back to OS fonts. Fetch them and rebuild:"
    log_error "  ${VENV_PYTHON} ${FETCH_FONTS}"
    exit 1
fi
log_info "  Bundled Noto fonts present in ${FONTS_DEST}"

log_info "Pre-compiling PuiKit Python files..."
compile_bytecode "${VENV_PYTHON}" "${PUIKIT_DEST}"

# Collect Python dependencies
log_info "Collecting Python dependencies..."
PACKAGES_DEST="${RESOURCES_DIR_BUNDLE}/python_packages"
mkdir -p "${PACKAGES_DEST}"

# Shared, platform-agnostic collector (also used by windows_app/build.ps1).
# Seeds come from pyproject.toml's [project] dependencies — on macOS that
# pulls the PyObjC framework closure the platform layer needs.
COLLECT_SCRIPT="${PROJECT_ROOT}/tools/collect_dependencies.py"

if [ -f "${COLLECT_SCRIPT}" ]; then
    # Use venv's Python to run the collection script
    if "${VENV_PYTHON}" "${COLLECT_SCRIPT}" --pyproject "${PROJECT_ROOT}/pyproject.toml" --dest "${PACKAGES_DEST}"; then
        log_success "Dependencies collected successfully"
    else
        log_error "Failed to collect dependencies"
        log_error "Please ensure all dependencies are installed: make install"
        exit 1
    fi
else
    log_warning "Dependency collection script not found at ${COLLECT_SCRIPT}"
    log_warning "Python packages will need to be added manually"
fi

# These were never compiled before, so PyObjC's bytecode was written into the
# installed bundle on first launch.
log_info "Pre-compiling Python dependencies..."
compile_bytecode "${VENV_PYTHON}" "${PACKAGES_DEST}"

# Copy application icon if it exists
# The committed app icon (regenerated from art/icon.svg by `make icons`),
# renamed to what Info.plist's CFBundleIconFile expects.
ICON_SOURCE="${PROJECT_ROOT}/keyhac/ui/assets/keyhac.icns"
if [ -f "${ICON_SOURCE}" ]; then
    log_info "Copying application icon..."
    cp "${ICON_SOURCE}" "${RESOURCES_DIR_BUNDLE}/Keyhac.icns"
else
    log_error "Application icon not found at ${ICON_SOURCE}; run 'make icons'"
    exit 1
fi

# Copy LICENSE file
LICENSE_SOURCE="${PROJECT_ROOT}/LICENSE"
if [ -f "${LICENSE_SOURCE}" ]; then
    log_info "Copying LICENSE file..."
    cp "${LICENSE_SOURCE}" "${RESOURCES_DIR_BUNDLE}/"
else
    log_warning "LICENSE file not found at ${LICENSE_SOURCE}"
fi

log_success "Resources copied successfully"

# ============================================================================
# Step 4: Embed Python
# ============================================================================

# Stdlib components Keyhac never imports. Called from both embedding paths
# below (framework copy and standard install), which is why it is a function -
# every path is guarded, since what a framework ships depends on how it was
# built.
#
# The tkinter set is the expensive one. _tkinter.so is the only binary in the
# whole bundle that links Tcl and Tk, and dropping it *before* Step 4b means
# delocate never vendors those two (~9 MB together) into lib-dynload/.dylibs -
# so there is deliberately nothing here that deletes them directly. idlelib and
# turtledemo are the only stdlib packages that would import tkinter, and both
# are developer toys in an app bundle. The lib-dynload _test*.so modules are
# the C half of the test suite whose Python half ("test/") the callers already
# remove. ensurepip and pydoc_data serve pip and pydoc, both already removed
# from bin/ just above. pip itself stays in the framework's site-packages:
# Sync Python Packages runs it as `python3 -m pip` (keyhac/core/
# python_packages.py, #272).
#
# Together: ~21 MB, and 13 fewer binaries to codesign and notarize.
prune_unused_stdlib() {
    stdlib="${PYTHON_DEST}/lib/python${PY_LIBVER}"

    for unused in tkinter idlelib turtledemo turtle.py ensurepip pydoc_data; do
        if [ -e "${stdlib}/${unused}" ]; then
            rm -rf "${stdlib}/${unused}"
            # A package takes its own __pycache__ with it, but a top-level
            # module leaves bytecode behind in the stdlib's shared one - and
            # the framework ships that bytecode precompiled, so this runs
            # before compileall could have written it.
            rm -f "${stdlib}/__pycache__/${unused%.py}".*.pyc
            log_info "  Removed lib/python${PY_LIBVER}/${unused}"
        fi
    done

    for unused in "${stdlib}"/lib-dynload/_tkinter.*.so "${stdlib}"/lib-dynload/_test*.so; do
        if [ -f "${unused}" ]; then
            rm -f "${unused}"
            log_info "  Removed lib-dynload/$(basename "${unused}")"
        fi
    done
}

# Make the embedded interpreter runnable as a program of its own. Two separate
# things stand in its way, and neither shows up in a build-machine test:
#
#  1. bin/pythonX.Y in a framework build is not the interpreter - it is the GUI
#     stub that re-execs Resources/Python.app/Contents/MacOS/Python (.../PythonT
#     in the free-threaded framework) so the
#     process can reach the window server. Nothing in this bundle wants that
#     (tkinter is pruned above, and the app has its own launcher), and
#     Python.app goes with the rest of Resources/, so the real interpreter
#     takes the stub's place in bin/.
#  2. Every Mach-O in bin/ still records the absolute path of the runtime it
#     was linked against - /opt/homebrew/Cellar/python@X.Y/... - so dyld fails
#     before Python starts on any Mac without that exact Homebrew formula.
#
# Both are why `Resources/bin/keyhac-mcp-bridge`, which execs this interpreter,
# could not run anywhere but here (#140); the app's own launcher links the
# runtime itself and was never affected, which is how it went unnoticed. The
# stdlib pre-compile below runs the interpreter too - it had been quietly
# falling through to the build machine's own Python via that absolute path.
#
# Called from both embedding paths, before anything runs the interpreter.
relocate_embedded_interpreter() {
    interpreter="${PYTHON_DEST}/Resources/Python.app/Contents/MacOS/${PY_FW}"
    if [ -f "${interpreter}" ] && [ -f "${PYTHON_DEST}/bin/python${PY_LIBVER}" ]; then
        cp "${interpreter}" "${PYTHON_DEST}/bin/python${PY_LIBVER}"
        chmod u+rwx "${PYTHON_DEST}/bin/python${PY_LIBVER}"
        log_info "  bin/python${PY_LIBVER}: replaced the GUI stub with the interpreter"
    fi

    # Rewrite by *reading* each load command rather than by matching
    # ${PYTHON_BASE_PREFIX}: Homebrew reaches its framework through
    # /opt/homebrew/opt/python@X.Y while the recorded dependency names the
    # versioned Cellar path underneath it, so the two strings differ and a
    # -change on the prefix would silently match nothing.
    while IFS= read -r -d '' exe; do
        file "${exe}" | grep -q "Mach-O" || continue
        exe_deps=$(otool -L "${exe}" | tail -n +2 | awk '{print $1}')
        rewritten=''
        # A here-string, not a pipe: the body of a piped `while` runs in a
        # subshell, where the failure branch below could not stop the build.
        while read -r dep; do
            case "${dep}" in
                @*) continue ;;
                # Framework build: the runtime sits one level above bin/.
                */${PY_FW}.framework/Versions/*/${PY_FW})
                    relocated="@executable_path/../${PY_FW}" ;;
                # Standard-Python build: libpythonX.Y.dylib, in bin/'s sibling.
                */libpython*.dylib)
                    relocated="@executable_path/../lib/$(basename "${dep}")" ;;
                *) continue ;;
            esac
            install_name_tool -change "${dep}" "${relocated}" "${exe}" \
                || { log_error "Failed to rewrite ${dep} in ${exe}"; exit 1; }
            rewritten=1
            log_info "  $(basename "${exe}"): ${dep} -> ${relocated}"
        done <<< "${exe_deps}"

        # An edited Mach-O no longer matches the signature it inherited from
        # the Python it was copied from, and dyld kills a binary whose
        # signature does not verify - including when the pre-compile step below
        # runs this very interpreter. Ad-hoc sign it back into a runnable
        # state; Step 6 replaces this with the real identity.
        if [ -n "${rewritten}" ]; then
            codesign --force --sign - "${exe}" \
                || { log_error "Failed to ad-hoc sign ${exe}"; exit 1; }
        fi
    done < <(find "${PYTHON_DEST}/bin" -type f -print0)

    # Guard: an interpreter still reaching outside the bundle is an MCP bridge
    # that runs on this machine only, and nothing else in the build says so.
    escaped_deps=$(find "${PYTHON_DEST}/bin" -type f -exec otool -L {} \; 2>/dev/null \
        | grep -E "^[[:space:]]+(/opt/homebrew|/usr/local|/opt/local|/Library/Frameworks|/Users/)" \
        | sort -u || true)
    if [ -n "${escaped_deps}" ]; then
        log_error "Embedded interpreter still depends on libraries outside the bundle:"
        echo "${escaped_deps}"
        exit 1
    fi
}

log_info "Step 4: Embedding Python..."

# A framework of the other name, from a build on the other kind of Python
# (Python.framework beside PythonT.framework), would ship as dead weight that
# Step 6 still signs.
for other_fw in "${FRAMEWORKS_DIR}"/Python*.framework; do
    if [ -d "${other_fw}" ] && [ "$(basename "${other_fw}")" != "${PY_FW}.framework" ]; then
        log_info "Removing $(basename "${other_fw}") from a previous build..."
        rm -rf "${other_fw}"
    fi
done

# Clean up old Python versions from previous builds
if [ -d "${FRAMEWORKS_DIR}/${PY_FW}.framework/Versions" ]; then
    log_info "Cleaning up old Python versions..."
    for old_version in "${FRAMEWORKS_DIR}/${PY_FW}.framework/Versions"/*; do
        if [ -d "${old_version}" ] && [ "$(basename "${old_version}")" != "Current" ] && [ "$(basename "${old_version}")" != "${PYTHON_VERSION}" ]; then
            log_info "  Removing old version: $(basename "${old_version}")"
            rm -rf "${old_version}"
        fi
    done
fi

# Determine Python source based on installation type
if [ "$USE_FRAMEWORK" = true ]; then
    # Python.framework installation
    PYTHON_SOURCE="${PYTHON_FRAMEWORK}/Versions/${PYTHON_VERSION}"
    if [ ! -d "${PYTHON_SOURCE}" ]; then
        log_error "${PY_FW}.framework not found at ${PYTHON_SOURCE}"
        exit 1
    fi
    
    # Copy Python.framework to bundle
    log_info "Copying ${PY_FW}.framework from ${PYTHON_SOURCE}..."
    PYTHON_DEST="${FRAMEWORKS_DIR}/${PY_FW}.framework/Versions/${PYTHON_VERSION}"
    mkdir -p "${PYTHON_DEST}"
    
    # Copy essential framework components
    if command -v rsync > /dev/null 2>&1; then
        rsync -a --no-perms --chmod=u+rw "${PYTHON_SOURCE}/${PY_FW}" "${PYTHON_DEST}/"
        rsync -a --no-perms --chmod=u+rw "${PYTHON_SOURCE}/Resources" "${PYTHON_DEST}/" 2>/dev/null || true
        rsync -a --no-perms --chmod=u+rw "${PYTHON_SOURCE}/lib" "${PYTHON_DEST}/"
        rsync -a --no-perms --chmod=u+rw "${PYTHON_SOURCE}/bin" "${PYTHON_DEST}/"
    else
        cp -R "${PYTHON_SOURCE}/${PY_FW}" "${PYTHON_DEST}/" 2>/dev/null || true
        cp -R "${PYTHON_SOURCE}/Resources" "${PYTHON_DEST}/" 2>/dev/null || true
        cp -R "${PYTHON_SOURCE}/lib" "${PYTHON_DEST}/"
        cp -R "${PYTHON_SOURCE}/bin" "${PYTHON_DEST}/"
        chmod -R u+rw "${PYTHON_DEST}" 2>/dev/null || true
    fi
    
    # Create version symlinks
    cd "${FRAMEWORKS_DIR}/${PY_FW}.framework/Versions"
    ln -sf "${PYTHON_VERSION}" Current
    cd "${FRAMEWORKS_DIR}/${PY_FW}.framework"
    ln -sf "Versions/Current/${PY_FW}" "${PY_FW}"
    ln -sf "Versions/Current/bin" bin
    
    # Create python3 symlink in bin directory
    log_info "Creating python3 symlink in bin directory..."
    cd "${PYTHON_DEST}/bin"
    if [ -f "python${PY_LIBVER}" ]; then
        ln -sf "python${PY_LIBVER}" python3
        log_info "  Created python3 -> python${PY_LIBVER}"
    fi
    
    # Add sitecustomize.py to disable user site-packages
    log_info "Adding sitecustomize.py to disable user site-packages..."
    SITECUSTOMIZE_SOURCE="${SCRIPT_DIR}/resources/sitecustomize.py"
    SITECUSTOMIZE_DEST="${PYTHON_DEST}/lib/python${PY_LIBVER}/sitecustomize.py"
    if [ -f "${SITECUSTOMIZE_SOURCE}" ]; then
        cp "${SITECUSTOMIZE_SOURCE}" "${SITECUSTOMIZE_DEST}"
        log_info "  Installed sitecustomize.py"
    else
        log_error "sitecustomize.py not found at ${SITECUSTOMIZE_SOURCE}"
        exit 1
    fi
    
    log_success "${PY_FW}.framework embedded successfully"
    
    # Remove unnecessary files from embedded Python
    log_info "Removing unnecessary files from embedded Python..."
    
    # Must run before Resources/ goes: the interpreter it installs into bin/ is
    # the one inside Resources/Python.app.
    relocate_embedded_interpreter

    # Remove Resources directory entirely (Info.plist not needed for embedded use)
    if [ -d "${PYTHON_DEST}/Resources" ]; then
        rm -rf "${PYTHON_DEST}/Resources"
        log_info "  Removed Resources/"
    fi

    # python.org signs Python.framework as a bundle, and that signature seals
    # Resources/Info.plist - just deleted. dyld then refuses to load the dylib
    # into the interpreter ("code signature invalid", errno=1), so every run of
    # the bundled Python during the build aborts, the standard-library
    # pre-compile below included; 2.5.0 shipped without stdlib bytecode because
    # of it. Homebrew's framework is linker-signed with nothing sealed beside
    # it, which is why this began only with the move to python.org. XeFM found
    # and fixed it in the same move. Step 6 writes a minimal Info.plist and
    # signs the framework for real.
    codesign --force --sign - "${PYTHON_DEST}/${PY_FW}" \
        || { log_error "Failed to ad-hoc sign ${PYTHON_DEST}/${PY_FW}"; exit 1; }

    # bin/ keeps the interpreter and its python3 alias, nothing else. The rest
    # are development tools (idle, pip, pydoc, pythonX.Y-config) and stubs:
    # the x86_64-only -intel64 launcher for Rosetta, which can never be the one
    # that runs (Keyhac's own executable is built for this machine alone, Step
    # 4c), and - in the free-threaded framework - a second pythonX.Y stub
    # beside pythonX.Yt that still names /Library/Frameworks. A list of what
    # to keep, because a list of what to drop missed every name the
    # free-threaded build spells differently.
    for tool in "${PYTHON_DEST}/bin/"*; do
        case "$(basename "${tool}")" in
            "python${PY_LIBVER}"|python3) continue ;;
        esac
        rm -f "${tool}"
        log_info "  Removed bin/$(basename "${tool}")"
    done

    # Remove pkg-config files
    if [ -d "${PYTHON_DEST}/lib/pkgconfig" ]; then
        rm -rf "${PYTHON_DEST}/lib/pkgconfig"
        log_info "  Removed lib/pkgconfig/"
    fi

    # Remove Python test suite (saves ~68MB)
    if [ -d "${PYTHON_DEST}/lib/python${PY_LIBVER}/test" ]; then
        rm -rf "${PYTHON_DEST}/lib/python${PY_LIBVER}/test"
        log_info "  Removed lib/python${PY_LIBVER}/test/"
    fi

    # tkinter/Tcl/Tk, IDLE, the C test modules, ensurepip, pydoc_data
    prune_unused_stdlib

    # Remove the static-linking config dir. It holds link-time artifacts only
    # (python.o, Makefile, makesetup) that are never loaded at runtime, and the
    # unsigned python.o object file fails notarization ("The binary is not
    # signed").
    for config_dir in "${PYTHON_DEST}/lib/python${PY_LIBVER}"/config-*; do
        if [ -d "${config_dir}" ]; then
            rm -rf "${config_dir}"
            log_info "  Removed lib/python${PY_LIBVER}/$(basename "${config_dir}")/"
        fi
    done

    log_success "Unnecessary files removed"

    # Pre-compile Python standard library, with the bundled interpreter so the
    # bytecode matches the runtime exactly. See compile_bytecode for why a
    # failure here stops the build.
    log_info "Pre-compiling Python standard library..."
    STDLIB_PATH="${PYTHON_DEST}/lib/python${PY_LIBVER}"
    BUNDLE_PYTHON="${PYTHON_DEST}/bin/python3"
    if [ ! -d "${STDLIB_PATH}" ] || [ ! -f "${BUNDLE_PYTHON}" ]; then
        log_error "No standard library or interpreter to compile it with under ${PYTHON_DEST}"
        exit 1
    fi
    compile_bytecode "${BUNDLE_PYTHON}" "${STDLIB_PATH}"

    # Update install names to use embedded framework
    log_info "Updating install names to use embedded framework..."
    # The old name is the source dylib's own install name, read rather than
    # assumed (the free-threaded framework's is .../PythonT.framework/.../
    # PythonT); and the result is checked, since install_name_tool -change
    # no-ops on a mismatch and the launcher would then load the build
    # machine's framework.
    OLD_LAUNCHER_DYLIB=$(otool -D "${PYTHON_SOURCE}/${PY_FW}" | awk '/^\// && !/:$/ {print; exit}')
    install_name_tool -change \
        "${OLD_LAUNCHER_DYLIB}" \
        "@executable_path/../Frameworks/${PY_FW}.framework/Versions/${PYTHON_VERSION}/${PY_FW}" \
        "${MACOS_DIR}/${APP_NAME}"
    if otool -L "${MACOS_DIR}/${APP_NAME}" | awk '/^\t/ && $1 !~ /^@/ && $1 !~ /^\/usr\/lib\// && $1 !~ /^\/System\//' | grep -q .; then
        log_error "${APP_NAME} still links a build-machine path:"
        otool -L "${MACOS_DIR}/${APP_NAME}"
        exit 1
    fi
else
    # Standard Python installation (mise, pyenv, homebrew, etc.)
    log_info "Copying Python from ${PYTHON_BASE_PREFIX}..."
    PYTHON_DEST="${FRAMEWORKS_DIR}/${PY_FW}.framework/Versions/${PYTHON_VERSION}"
    mkdir -p "${PYTHON_DEST}"
    
    # Copy Python components (excluding problematic symlinks from source)
    if command -v rsync > /dev/null 2>&1; then
        rsync -a --no-perms --chmod=u+rw "${PYTHON_BASE_PREFIX}/lib" "${PYTHON_DEST}/"
        rsync -a --no-perms --chmod=u+rw "${PYTHON_BASE_PREFIX}/bin" "${PYTHON_DEST}/"
        rsync -a --no-perms --chmod=u+rw "${PYTHON_BASE_PREFIX}/include" "${PYTHON_DEST}/" 2>/dev/null || true
    else
        cp -R "${PYTHON_BASE_PREFIX}/lib" "${PYTHON_DEST}/"
        cp -R "${PYTHON_BASE_PREFIX}/bin" "${PYTHON_DEST}/"
        cp -R "${PYTHON_BASE_PREFIX}/include" "${PYTHON_DEST}/" 2>/dev/null || true
        chmod -R u+rw "${PYTHON_DEST}" 2>/dev/null || true
    fi
    
    # Remove problematic symlinks that were copied from source Python
    # These are framework-level symlinks that don't belong in version-specific directory
    log_info "Removing broken symlinks from copied Python..."
    if [ -L "${PYTHON_DEST}/bin/bin" ]; then
        rm -f "${PYTHON_DEST}/bin/bin"
        log_info "  Removed ${PYTHON_DEST}/bin/bin"
    fi
    if [ -L "${PYTHON_DEST}/lib/lib" ]; then
        rm -f "${PYTHON_DEST}/lib/lib"
        log_info "  Removed ${PYTHON_DEST}/lib/lib"
    fi
    if [ -L "${PYTHON_DEST}/${PYTHON_VERSION}" ]; then
        rm -f "${PYTHON_DEST}/${PYTHON_VERSION}"
        log_info "  Removed ${PYTHON_DEST}/${PYTHON_VERSION}"
    fi
    
    # Add sitecustomize.py to disable user site-packages
    log_info "Adding sitecustomize.py to disable user site-packages..."
    SITECUSTOMIZE_SOURCE="${SCRIPT_DIR}/resources/sitecustomize.py"
    SITECUSTOMIZE_DEST="${PYTHON_DEST}/lib/python${PY_LIBVER}/sitecustomize.py"
    if [ -f "${SITECUSTOMIZE_SOURCE}" ]; then
        cp "${SITECUSTOMIZE_SOURCE}" "${SITECUSTOMIZE_DEST}"
        log_info "  Installed sitecustomize.py"
    else
        log_error "sitecustomize.py not found at ${SITECUSTOMIZE_SOURCE}"
        exit 1
    fi
    
    # Create python3 symlink in bin directory
    log_info "Creating python3 symlink in bin directory..."
    if [ -f "${PYTHON_DEST}/bin/python${PY_LIBVER}" ]; then
        (cd "${PYTHON_DEST}/bin" && ln -sf "python${PY_LIBVER}" python3)
        log_info "  Created python3 -> python${PY_LIBVER}"
    fi
    
    # Create version symlinks
    log_info "Creating framework-level symlinks..."
    VERSIONS_DIR="${FRAMEWORKS_DIR}/${PY_FW}.framework/Versions"
    FRAMEWORK_DIR="${FRAMEWORKS_DIR}/${PY_FW}.framework"
    
    # Create Current -> 3.12 symlink
    (cd "${VERSIONS_DIR}" && ln -sfn "${PYTHON_VERSION}" Current)
    log_info "  Created ${VERSIONS_DIR}/Current -> ${PYTHON_VERSION}"
    
    # Create framework-level bin and lib symlinks (use -n to avoid following symlinks)
    (cd "${FRAMEWORK_DIR}" && ln -sfn "Versions/Current/bin" bin)
    (cd "${FRAMEWORK_DIR}" && ln -sfn "Versions/Current/lib" lib)
    log_info "  Created ${FRAMEWORK_DIR}/bin -> Versions/Current/bin"
    log_info "  Created ${FRAMEWORK_DIR}/lib -> Versions/Current/lib"
    
    log_success "Python embedded successfully"
    
    # Remove unnecessary files from embedded Python
    log_info "Removing unnecessary files from embedded Python..."
    
    # Remove development tools from bin/
    for tool in "idle${PY_LIBVER}" pip3 "pip${PY_LIBVER}" "pydoc${PY_LIBVER}" "python${PY_LIBVER}-config"; do
        if [ -f "${PYTHON_DEST}/bin/${tool}" ]; then
            rm -f "${PYTHON_DEST}/bin/${tool}"
            log_info "  Removed bin/${tool}"
        fi
    done

    # The Rosetta launcher, as in the framework path above.
    for tool in "python${PY_LIBVER}-intel64" python3-intel64; do
        if [ -e "${PYTHON_DEST}/bin/${tool}" ] || [ -L "${PYTHON_DEST}/bin/${tool}" ]; then
            rm -f "${PYTHON_DEST}/bin/${tool}"
            log_info "  Removed bin/${tool}"
        fi
    done

    # Remove pkg-config files
    if [ -d "${PYTHON_DEST}/lib/pkgconfig" ]; then
        rm -rf "${PYTHON_DEST}/lib/pkgconfig"
        log_info "  Removed lib/pkgconfig/"
    fi

    # Remove Python test suite (saves ~68MB)
    if [ -d "${PYTHON_DEST}/lib/python${PY_LIBVER}/test" ]; then
        rm -rf "${PYTHON_DEST}/lib/python${PY_LIBVER}/test"
        log_info "  Removed lib/python${PY_LIBVER}/test/"
    fi

    # tkinter/Tcl/Tk, IDLE, the C test modules, ensurepip, pydoc_data
    prune_unused_stdlib

    # Remove the static-linking config dir (link-time artifacts only; its
    # unsigned python.o fails notarization).
    for config_dir in "${PYTHON_DEST}/lib/python${PY_LIBVER}"/config-*; do
        if [ -d "${config_dir}" ]; then
            rm -rf "${config_dir}"
            log_info "  Removed lib/python${PY_LIBVER}/$(basename "${config_dir}")/"
        fi
    done

    log_success "Unnecessary files removed"

    # Before the pre-compile below, which runs the interpreter.
    relocate_embedded_interpreter

    # Pre-compile Python standard library, with the bundled interpreter so the
    # bytecode matches the runtime exactly. See compile_bytecode for why a
    # failure here stops the build.
    log_info "Pre-compiling Python standard library..."
    STDLIB_PATH="${PYTHON_DEST}/lib/python${PY_LIBVER}"
    BUNDLE_PYTHON="${PYTHON_DEST}/bin/python3"
    if [ ! -d "${STDLIB_PATH}" ] || [ ! -f "${BUNDLE_PYTHON}" ]; then
        log_error "No standard library or interpreter to compile it with under ${PYTHON_DEST}"
        exit 1
    fi
    compile_bytecode "${BUNDLE_PYTHON}" "${STDLIB_PATH}"
    
    # Update install names for Python shared library
    log_info "Updating install names to use embedded Python..."
    # Find the Python shared library
    PYTHON_LIB=$(find "${PYTHON_DEST}/lib" -name "libpython${PY_LIBVER}*.dylib" -type f | head -1)
    if [ -n "${PYTHON_LIB}" ]; then
        PYTHON_LIB_NAME=$(basename "${PYTHON_LIB}")
        
        # Update the Keyhac executable to use bundled Python library
        install_name_tool -change \
            "${PYTHON_BASE_PREFIX}/lib/${PYTHON_LIB_NAME}" \
            "@executable_path/../Frameworks/${PY_FW}.framework/Versions/${PYTHON_VERSION}/lib/${PYTHON_LIB_NAME}" \
            "${MACOS_DIR}/${APP_NAME}" 2>/dev/null || true
        
        # Update the Python library's own install name (id)
        install_name_tool -id \
            "@executable_path/../Frameworks/${PY_FW}.framework/Versions/${PYTHON_VERSION}/lib/${PYTHON_LIB_NAME}" \
            "${PYTHON_LIB}"
        log_info "  Updated Python library install name"
        
        # Check for and update any external library dependencies
        EXTERNAL_LIBS=$(otool -L "${PYTHON_LIB}" | grep -E "/(opt|usr/local|Users)" | grep -v "/usr/lib" | grep -v "/System" | awk '{print $1}')
        if [ -n "${EXTERNAL_LIBS}" ]; then
            log_info "  Warning: Python library has external dependencies:"
            echo "${EXTERNAL_LIBS}" | while read -r lib; do
                log_info "    - ${lib}"
            done
            log_info "  These libraries must be available on the target system"
        fi
    fi
fi

log_success "Install names updated"

# ============================================================================
# Step 4b: Make the bundle self-contained (vendor external dylibs)
# ============================================================================
#
# Python's C-extension modules (_ssl, _hashlib, _sqlite3, _lzma, _zstd,
# _decimal, ...) are dynamically linked against Homebrew libraries that live
# OUTSIDE the bundle, e.g. /opt/homebrew/opt/openssl@3/lib/libssl.3.dylib.
# On a Mac without those exact Homebrew formulae the app fails to launch with
# "Library not loaded: /opt/homebrew/...". delocate copies each such library
# into a .dylibs/ folder next to the extensions and rewrites their load
# commands to @loader_path, so the bundle runs on any Mac.

log_info "Step 4b: Vendoring external dynamic libraries (delocate)..."

# The Homebrew framework copy can leave dangling / self-referential symlinks
# (e.g. Versions/${PYTHON_VERSION}/${PYTHON_VERSION} -> ${PYTHON_VERSION}).
# They are unused by Keyhac but trip up delocate's directory walk, so remove any
# broken symlinks first.
BROKEN_LINKS=$(find "${APP_BUNDLE}" -type l ! -exec test -e {} \; -print 2>/dev/null | wc -l | tr -d ' ')
if [ "${BROKEN_LINKS}" != "0" ]; then
    log_info "  Removing ${BROKEN_LINKS} broken symlink(s) from the bundle"
    find "${APP_BUNDLE}" -type l ! -exec test -e {} \; -delete 2>/dev/null || true
fi

# Ensure delocate is available in the build venv.
DELOCATE_PATH="${PROJECT_ROOT}/.venv/bin/delocate-path"
if [ ! -x "${DELOCATE_PATH}" ]; then
    log_info "  delocate not found in venv; installing..."
    if ! "${VENV_PYTHON}" -m pip install --quiet delocate; then
        log_error "Failed to install 'delocate'. Install it and re-run the build:"
        log_error "  ${VENV_PYTHON} -m pip install delocate"
        exit 1
    fi
fi

# Delocate only the lib-dynload tree so the vendored .dylibs/ folder stays
# inside Contents/ and the main executable and Python.framework (already wired
# with @executable_path) are left untouched. This is the only part of the
# bundle with external dependencies; the pip packages under Resources ship
# self-contained wheels.
LIB_DYNLOAD="${FRAMEWORKS_DIR}/${PY_FW}.framework/Versions/${PYTHON_VERSION}/lib/python${PY_LIBVER}/lib-dynload"
if [ -d "${LIB_DYNLOAD}" ]; then
    "${DELOCATE_PATH}" "${LIB_DYNLOAD}"
    log_info "  Vendored external libraries into ${LIB_DYNLOAD}/.dylibs"

    # Verify no C-extension still depends on a library outside the bundle.
    EXTERNAL_DEPS=$(find "${LIB_DYNLOAD}" -name "*.so" -exec otool -L {} \; 2>/dev/null \
        | grep -E "^[[:space:]]+(/opt/homebrew|/usr/local|/opt/local|/Users/)" | sort -u || true)
    if [ -n "${EXTERNAL_DEPS}" ]; then
        log_warning "  Some extensions still reference external libraries:"
        echo "${EXTERNAL_DEPS}"
        log_warning "  The app may fail to launch on machines without these libraries."
    else
        log_success "  All C-extension modules are self-contained"
    fi
else
    log_warning "  lib-dynload not found at ${LIB_DYNLOAD}; skipping delocate"
fi

# ============================================================================
# Step 4c: Drop the architectures the launcher cannot run
# ============================================================================
#
# python.org ships its framework universal2, and so do the PyObjC wheels; that
# is not Intel support. The launcher is compiled without -arch, so it is built
# for this machine alone, and a process started from an executable with no
# x86_64 slice never maps a byte of the x86_64 code behind it - every foreign
# slice is weight in the DMG and one more thing to sign and notarize. 2.6.0
# carried 106 universal binaries and an x86_64-only interpreter (#273).
#
# The slices follow the launcher rather than a hardcoded arm64: a build on an
# Intel Mac thins to x86_64 by the same rule, and a launcher built universal
# makes the thinning stand aside.
#
# lipo rewrites the file, so the signature it carried no longer matches. Re-sign
# ad-hoc at once - an unsigned Mach-O cannot exec on Apple Silicon at all - and
# Step 6 replaces that with the real identity.

LAUNCHER_ARCHS=$(lipo -archs "${MACOS_DIR}/${APP_NAME}" 2>/dev/null)
if [ -z "${LAUNCHER_ARCHS}" ]; then
    log_error "Could not read the architectures of ${MACOS_DIR}/${APP_NAME}"
    exit 1
fi
BUNDLE_MACHOS=$(bundle_machos "${APP_BUNDLE}")

if [ "$(echo "${LAUNCHER_ARCHS}" | wc -w | tr -d ' ')" != "1" ]; then
    log_info "Step 4c: Launcher is ${LAUNCHER_ARCHS}; keeping every slice"
else
    BUNDLE_ARCH="${LAUNCHER_ARCHS}"
    log_info "Step 4c: Thinning universal binaries to ${BUNDLE_ARCH}..."

    THINNED=0
    BYTES_BEFORE=0
    BYTES_AFTER=0
    while IFS= read -r macho; do
        [ -n "${macho}" ] || continue
        MACHO_ARCHS=$(lipo -archs "${macho}" 2>/dev/null)
        [ "$(echo "${MACHO_ARCHS}" | wc -w | tr -d ' ')" -gt 1 ] || continue
        if ! echo "${MACHO_ARCHS}" | tr ' ' '\n' | grep -qx "${BUNDLE_ARCH}"; then
            log_error "${macho#${APP_BUNDLE}/} has no ${BUNDLE_ARCH} slice"
            exit 1
        fi
        SIZE_BEFORE=$(stat -f%z "${macho}")
        # Written back through the original path so the file keeps its mode:
        # the interpreter has to stay executable.
        if ! lipo -thin "${BUNDLE_ARCH}" "${macho}" -output "${macho}.thin"; then
            log_error "Failed to thin ${macho#${APP_BUNDLE}/}"
            exit 1
        fi
        cat "${macho}.thin" > "${macho}"
        rm -f "${macho}.thin"
        codesign --force --sign - "${macho}" 2>/dev/null \
            || { log_error "Failed to ad-hoc sign ${macho#${APP_BUNDLE}/}"; exit 1; }
        THINNED=$((THINNED + 1))
        BYTES_BEFORE=$((BYTES_BEFORE + SIZE_BEFORE))
        BYTES_AFTER=$((BYTES_AFTER + $(stat -f%z "${macho}")))
    done <<< "${BUNDLE_MACHOS}"

    log_success "  Thinned ${THINNED} binaries to ${BUNDLE_ARCH}, \
$(( (BYTES_BEFORE - BYTES_AFTER) / 1024 / 1024 ))MB saved"
fi

# Guard, whichever branch ran: no Mach-O may carry an architecture the
# launcher lacks. Thinning only touches universal files, so this is also what
# catches a single-architecture binary for the wrong machine - the -intel64
# interpreter was one.
FOREIGN=""
while IFS= read -r macho; do
    [ -n "${macho}" ] || continue
    for arch in $(lipo -archs "${macho}" 2>/dev/null); do
        if ! echo "${LAUNCHER_ARCHS}" | tr ' ' '\n' | grep -qx "${arch}"; then
            FOREIGN="${FOREIGN}    ${arch}: ${macho#${APP_BUNDLE}/}
"
        fi
    done
done <<< "${BUNDLE_MACHOS}"
if [ -n "${FOREIGN}" ]; then
    log_error "These binaries carry code the ${LAUNCHER_ARCHS} launcher can never run:"
    printf '%s' "${FOREIGN}" >&2
    exit 1
fi
log_success "  Every binary matches the launcher (${LAUNCHER_ARCHS})"

# ============================================================================
# Step 4d: Generate third-party license notices
# ============================================================================
#
# Build an aggregated THIRD_PARTY_NOTICES.txt from the license text shipped with
# every bundled Python distribution (python_packages/*.dist-info), plus the
# components that are not Python distributions: the embedded CPython interpreter,
# the copied-in PuiKit source, and the bundled Noto fonts. The generator fails
# the build if any bundled distribution has no discoverable license text, so an
# incomplete notice can never ship. The script is stdlib-only and platform-
# agnostic - the Windows bundle build reuses it the same way.

log_info "Step 4d: Generating third-party license notices..."

NOTICES_SCRIPT="${PROJECT_ROOT}/tools/generate_third_party_notices.py"
NOTICES_OUT="${RESOURCES_DIR_BUNDLE}/THIRD_PARTY_NOTICES.txt"

if [ ! -f "${NOTICES_SCRIPT}" ]; then
    log_error "Notices generator not found at ${NOTICES_SCRIPT}"
    exit 1
fi

NOTICES_EXTRAS=()

# Embedded interpreter's PSF license (under lib/, survives the Resources/
# cleanup performed while embedding Python above).
PYTHON_LICENSE="${PYTHON_DEST}/lib/python${PY_LIBVER}/LICENSE.txt"
if [ -f "${PYTHON_LICENSE}" ]; then
    NOTICES_EXTRAS+=(--extra "Python ${PYTHON_VERSION} interpreter and standard library (Python Software Foundation License Agreement)=${PYTHON_LICENSE}")
else
    log_warning "Python LICENSE.txt not found at ${PYTHON_LICENSE}; the interpreter will not be listed in the generated notices"
fi

# PuiKit's LICENSE location depends on how PuiKit is installed:
#   * editable checkout (PUIKIT_DIR / ../puikit): LICENSE sits at the checkout
#     root, one level above the package directory resolved into PUIKIT_SRC.
#   * published wheel: LICENSE ships inside puikit-*.dist-info (.../licenses/LICENSE).
# In the wheel case the package dir's parent IS the venv site-packages, which
# holds that .dist-info; in the editable case the checkout-root LICENSE is found
# first. So a single parent path resolves both layouts.
PUIKIT_PARENT="$(dirname "${PUIKIT_SRC}")"
PUIKIT_LICENSE="${PUIKIT_PARENT}/LICENSE"
if [ ! -f "${PUIKIT_LICENSE}" ]; then
    # …/site-packages/puikit-*.dist-info/licenses/LICENSE is 3 levels down.
    PUIKIT_LICENSE="$(find "${PUIKIT_PARENT}" -maxdepth 3 -ipath '*puikit-*.dist-info*' \
                      -iname 'LICEN[SC]E*' -type f 2>/dev/null | head -n 1)"
fi
if [ -n "${PUIKIT_LICENSE}" ] && [ -f "${PUIKIT_LICENSE}" ]; then
    NOTICES_EXTRAS+=(--extra "PuiKit (MIT License)=${PUIKIT_LICENSE}")
else
    log_error "PuiKit LICENSE not found (looked for ${PUIKIT_PARENT}/LICENSE and puikit-*.dist-info under ${PUIKIT_PARENT})"
    exit 1
fi

# desktop-io's LICENSE, found the same two ways as PuiKit's.
DESKTOP_IO_PARENT="$(dirname "${DESKTOP_IO_SRC}")"
DESKTOP_IO_LICENSE="${DESKTOP_IO_PARENT}/LICENSE"
if [ ! -f "${DESKTOP_IO_LICENSE}" ]; then
    DESKTOP_IO_LICENSE="$(find "${DESKTOP_IO_PARENT}" -maxdepth 3 -ipath '*desktop_io-*.dist-info*' \
                          -iname 'LICEN[SC]E*' -type f 2>/dev/null | head -n 1)"
fi
if [ -n "${DESKTOP_IO_LICENSE}" ] && [ -f "${DESKTOP_IO_LICENSE}" ]; then
    NOTICES_EXTRAS+=(--extra "desktop-io (MIT License)=${DESKTOP_IO_LICENSE}")
else
    log_error "desktop-io LICENSE not found (looked for ${DESKTOP_IO_PARENT}/LICENSE and desktop_io-*.dist-info under ${DESKTOP_IO_PARENT})"
    exit 1
fi

# Bundled fonts (SIL OFL 1.1); the license files were copied alongside the
# font files. The CJK pair has its own OFL text.
FONTS_OFL="${FONTS_DEST}/OFL.txt"
if [ -f "${FONTS_OFL}" ]; then
    NOTICES_EXTRAS+=(--extra "Noto Sans & Noto Sans Mono fonts (SIL Open Font License 1.1)=${FONTS_OFL}")
else
    log_error "Font license OFL.txt not found at ${FONTS_OFL}"
    exit 1
fi
FONTS_OFL_CJK="${FONTS_DEST}/OFL-CJK.txt"
if [ -f "${FONTS_OFL_CJK}" ]; then
    NOTICES_EXTRAS+=(--extra "Noto Sans CJK JP fonts (SIL Open Font License 1.1)=${FONTS_OFL_CJK}")
fi

if "${VENV_PYTHON}" "${NOTICES_SCRIPT}" \
        --title "Keyhac" \
        --scan "${PACKAGES_DEST}" \
        "${NOTICES_EXTRAS[@]}" \
        --output "${NOTICES_OUT}"; then
    log_success "Third-party notices written to ${NOTICES_OUT}"
else
    log_error "Failed to generate third-party license notices (see errors above)"
    exit 1
fi

# ============================================================================
# Step 5: Generate Info.plist
# ============================================================================

log_info "Step 5: Generating Info.plist..."

TEMPLATE_FILE="${RESOURCES_DIR}/Info.plist.template"
PLIST_FILE="${CONTENTS_DIR}/Info.plist"

if [ ! -f "${TEMPLATE_FILE}" ]; then
    log_error "Info.plist template not found at ${TEMPLATE_FILE}"
    exit 1
fi

# Substitute version number
log_info "Substituting version: ${VERSION}"
# BUNDLE_ID is crftwr.Keyhac2 and stays that way: 2.0.0 shipped notarized
# under it, and the identifier is what TCC keys the Accessibility grant (and
# NSUserDefaults the saved window frames) on - renaming it now would silently
# revoke both for every installed 2.x. Reusing keyhac-mac 1.x's crftwr.Keyhac
# would have inherited its Accessibility grant, but that window closed with
# 2.0.0; the two versions could never coexist anyway, sharing
# ~/.keyhac/config.py and clipboard.json. The override remains for local
# experiments only - a distributable build uses the default.
BUNDLE_ID="${BUNDLE_ID:-crftwr.Keyhac2}"
log_info "Bundle identifier: ${BUNDLE_ID}"

# LSMinimumSystemVersion is only true if every Mach-O in the bundle runs that
# far back, so the finished bundle is measured before the plist promises it. A
# binary above the floor is a build error, not a warning: the plist would let a
# Mac launch the app and dyld would then refuse the binary, or - when the
# launcher itself is the one above - the Mac refuses with a version dialog,
# which is how 2.5.0 shipped to macOS 26 users unable to start it.
log_info "Checking every binary in the bundle runs on macOS ${MACOS_MIN_VERSION}..."
ABOVE_FLOOR=""
while IFS= read -r macho; do
    [ -n "${macho}" ] || continue
    file -b "${macho}" | grep -q "Mach-O" || continue
    MACHO_MIN=$(macho_min_os "${macho}")
    [ -n "${MACHO_MIN}" ] || continue
    if version_gt "${MACHO_MIN}" "${MACOS_MIN_VERSION}"; then
        ABOVE_FLOOR="${ABOVE_FLOOR}    macOS ${MACHO_MIN}: ${macho#${APP_BUNDLE}/}
"
    fi
done <<MACHO_LIST
$(find "${APP_BUNDLE}" -type f \( -perm -u+x -o -name "*.so" -o -name "*.dylib" \) 2>/dev/null)
MACHO_LIST
if [ -n "${ABOVE_FLOOR}" ]; then
    log_error "These binaries need a newer macOS than the ${MACOS_MIN_VERSION} the bundle targets:"
    printf '%s' "${ABOVE_FLOOR}" >&2
    log_error "Rebuild them for ${MACOS_MIN_VERSION}, or raise MACOS_MIN_VERSION deliberately."
    exit 1
fi
log_success "  Every binary runs on macOS ${MACOS_MIN_VERSION}"

sed -e "s/{{VERSION}}/${VERSION}/g" -e "s/{{BUNDLE_ID}}/${BUNDLE_ID}/g" \
    -e "s/{{MIN_OS}}/${MACOS_MIN_VERSION}/g" \
    "${TEMPLATE_FILE}" > "${PLIST_FILE}"

# Validate Info.plist is valid XML
if ! plutil -lint "${PLIST_FILE}" > /dev/null 2>&1; then
    log_error "Generated Info.plist is not valid XML"
    exit 1
fi

log_success "Info.plist generated and validated"

# ============================================================================
# Step 6: Code Signing (always; identity optional)
# ============================================================================
#
# With CODESIGN_IDENTITY set, this is the distributable signing pass: every
# Mach-O binary inside the bundle signed with a secure timestamp and the
# Hardened Runtime, from the inside out (nested libraries first, the .app
# last) - signing the .app alone is not enough for Gatekeeper /
# notarization. The embedded CPython interpreter loads C-extension modules
# (.so) and vendored dylibs at runtime, so it also needs the entitlements in
# resources/entitlements.plist.
#
# Without an identity the same sweep runs with an ad-hoc signature
# (codesign -s -). Skipping is not an option: the embed steps above rewrite
# install names in the copied binaries (install_name_tool), which
# invalidates their original signatures, and arm64 dyld refuses to load a
# binary whose signature no longer matches its content - the app aborts at
# launch with "code signature invalid". Ad-hoc carries no identity, secure
# timestamp, Hardened Runtime, or entitlements: it makes the build run on
# this machine, not distributable.

if [ -n "${CODESIGN_IDENTITY}" ]; then
    log_info "Step 6: Code signing bundle (inside-out, Hardened Runtime)..."

    ENTITLEMENTS_FILE="${RESOURCES_DIR}/entitlements.plist"
    if [ ! -f "${ENTITLEMENTS_FILE}" ]; then
        log_error "Entitlements file not found at ${ENTITLEMENTS_FILE}"
        exit 1
    fi

    # Common codesign invocation: replace any existing signature, embed a
    # secure timestamp, opt into the Hardened Runtime, and apply the embedded
    # interpreter entitlements.
    SIGN=(codesign --force --timestamp --options runtime \
          --entitlements "${ENTITLEMENTS_FILE}" --sign "${CODESIGN_IDENTITY}")
else
    log_info "Step 6: Ad-hoc code signing (CODESIGN_IDENTITY not set; dev build)..."
    SIGN=(codesign --force --sign -)
fi

    # The Python-embedding step above strips the framework's Resources/ dir,
    # which removes the Info.plist codesign needs to seal Python.framework as a
    # nested bundle. Synthesize a minimal one so the framework signs cleanly and
    # `codesign --verify --deep` accepts it as valid nested code.
    FRAMEWORK_VERSION_DIR="${FRAMEWORKS_DIR}/${PY_FW}.framework/Versions/${PYTHON_VERSION}"
    if [ -d "${FRAMEWORK_VERSION_DIR}" ] && [ ! -f "${FRAMEWORK_VERSION_DIR}/Resources/Info.plist" ]; then
        log_info "  Writing minimal ${PY_FW}.framework Info.plist for signing..."
        mkdir -p "${FRAMEWORK_VERSION_DIR}/Resources"
        cat > "${FRAMEWORK_VERSION_DIR}/Resources/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleIdentifier</key><string>org.python.$(echo "${PY_FW}" | tr '[:upper:]' '[:lower:]')</string>
    <key>CFBundleName</key><string>${PY_FW}</string>
    <key>CFBundleExecutable</key><string>${PY_FW}</string>
    <key>CFBundlePackageType</key><string>FMWK</string>
    <key>CFBundleShortVersionString</key><string>${PYTHON_VERSION}</string>
    <key>CFBundleVersion</key><string>${PYTHON_VERSION}</string>
</dict>
</plist>
PLIST
    fi

    # 1. Nested Mach-O libraries: extension modules (.so) and dylibs, including
    #    the vendored .dylibs/ from delocate and any shipped inside pip packages.
    log_info "  Signing nested libraries (.so / .dylib)..."
    while IFS= read -r -d '' lib; do
        "${SIGN[@]}" "${lib}" || { log_error "Failed to sign ${lib}"; exit 1; }
    done < <(find "${APP_BUNDLE}" -type f \( -name "*.so" -o -name "*.dylib" \) -print0)

    # 1b. delocate also vendors extensionless framework binaries (e.g. Tcl/Tk
    #     out of python.org's Tcl.framework/Tk.framework) into .dylibs/, and its
    #     install_name_tool rewrite invalidates their upstream signatures —
    #     notarization rejects them ("The signature of the binary is invalid").
    #     Sweep .dylibs/ again by content for anything the extension match missed.
    log_info "  Signing extensionless vendored libraries in .dylibs/..."
    while IFS= read -r -d '' lib; do
        case "${lib}" in *.so|*.dylib) continue ;; esac
        file "${lib}" | grep -q "Mach-O" || continue
        "${SIGN[@]}" "${lib}" || { log_error "Failed to sign ${lib}"; exit 1; }
    done < <(find "${APP_BUNDLE}" -path "*/.dylibs/*" -type f -print0)

    # 2. Standalone Mach-O executables inside the framework's bin/ (e.g.
    #    pythonX.Y). Skip symlinks and non-Mach-O helper scripts.
    log_info "  Signing embedded interpreter executables..."
    FRAMEWORK_BIN_DIR="${FRAMEWORK_VERSION_DIR}/bin"
    if [ -d "${FRAMEWORK_BIN_DIR}" ]; then
        while IFS= read -r -d '' exe; do
            if file "${exe}" | grep -q "Mach-O"; then
                "${SIGN[@]}" "${exe}" || { log_error "Failed to sign ${exe}"; exit 1; }
            fi
        done < <(find "${FRAMEWORK_BIN_DIR}" -type f -print0)
    fi

    # 3. Python.framework itself (seals its versioned contents as nested code).
    #    Present only in the Python.framework build path; the standard-Python
    #    path ships libpythonX.Y.dylib instead, already signed in step 1.
    if [ -f "${FRAMEWORK_VERSION_DIR}/${PY_FW}" ]; then
        log_info "  Signing ${PY_FW}.framework..."
        "${SIGN[@]}" "${FRAMEWORKS_DIR}/${PY_FW}.framework" \
            || { log_error "Failed to sign ${PY_FW}.framework"; exit 1; }
    fi

    # 4. The main executable.
    log_info "  Signing main executable..."
    "${SIGN[@]}" "${MACOS_DIR}/${APP_NAME}" \
        || { log_error "Failed to sign ${APP_NAME}"; exit 1; }

    # 5. The .app bundle last: the outermost seal over everything above.
    log_info "  Signing app bundle..."
    "${SIGN[@]}" "${APP_BUNDLE}" \
        || { log_error "Failed to sign ${APP_BUNDLE}"; exit 1; }

# Verify the whole static code tree strictly (as Gatekeeper would).
log_info "  Verifying signature..."
if codesign --verify --deep --strict --verbose=2 "${APP_BUNDLE}"; then
    log_success "Code signing completed and verified"
else
    log_error "Code signing verification failed"
    exit 1
fi
if [ -n "${CODESIGN_IDENTITY}" ]; then
    log_info "  (After notarization, confirm Gatekeeper acceptance with:"
    log_info "     spctl -a -vvv --type exec \"${APP_BUNDLE}\")"
fi

# ============================================================================
# Step 7: Notarization (optional; requires signing)
# ============================================================================
#
# Submits the signed .app to Apple's notary service and staples the resulting
# ticket, so the app launches without Gatekeeper warnings even offline. Skipped
# unless NOTARY_PROFILE names a notarytool keychain profile (see the config
# section above for how to create one). create_dmg.sh notarizes the DMG too.

if [ -n "${NOTARY_PROFILE}" ]; then
    if [ -z "${CODESIGN_IDENTITY}" ]; then
        log_error "NOTARY_PROFILE is set but CODESIGN_IDENTITY is not."
        log_error "A notarized app must be signed first; set CODESIGN_IDENTITY and rebuild."
        exit 1
    fi

    log_info "Step 7: Notarizing app bundle..."

    # notarytool accepts a .zip/.dmg/.pkg, not a raw .app; ditto preserves the
    # bundle's symlinks and signatures inside the zip.
    NOTARIZE_ZIP="${BUILD_DIR}/${APP_NAME}-notarize.zip"
    rm -f "${NOTARIZE_ZIP}"
    log_info "  Packaging app for submission..."
    /usr/bin/ditto -c -k --keepParent "${APP_BUNDLE}" "${NOTARIZE_ZIP}"

    log_info "  Submitting to Apple notary service (this can take a few minutes)..."
    # notarytool submit --wait exits 0 even when the verdict is Invalid, so the
    # exit code alone is not a success signal — parse the reported status. tee
    # keeps the live progress output visible while capturing it.
    SUBMIT_OUTPUT=$(xcrun notarytool submit "${NOTARIZE_ZIP}" \
            --keychain-profile "${NOTARY_PROFILE}" --wait 2>&1 | tee /dev/stderr) || true
    SUBMISSION_ID=$(echo "${SUBMIT_OUTPUT}" | sed -n 's/^[[:space:]]*id: //p' | head -1)
    if echo "${SUBMIT_OUTPUT}" | grep -q "status: Accepted"; then
        log_info "  Stapling notarization ticket to the app..."
        xcrun stapler staple "${APP_BUNDLE}"
        xcrun stapler validate "${APP_BUNDLE}"
        rm -f "${NOTARIZE_ZIP}"
        log_success "Notarization completed and stapled"
    else
        log_error "Notarization was not accepted."
        if [ -n "${SUBMISSION_ID}" ]; then
            log_error "Notary log for submission ${SUBMISSION_ID}:"
            xcrun notarytool log "${SUBMISSION_ID}" \
                --keychain-profile "${NOTARY_PROFILE}" >&2 || true
        else
            log_error "Could not determine the submission id; list recent ones with:"
            log_error "  xcrun notarytool history --keychain-profile \"${NOTARY_PROFILE}\""
        fi
        rm -f "${NOTARIZE_ZIP}"
        exit 1
    fi
else
    log_info "Step 7: Skipping notarization (NOTARY_PROFILE not set)"
fi

# ============================================================================
# Build Complete
# ============================================================================

log_success "Build completed successfully!"
log_info "Application bundle: ${APP_BUNDLE}"
log_info ""
log_info "To run the application:"
log_info "  open ${APP_BUNDLE}"
log_info ""
log_info "To install to Applications:"
log_info "  cp -R ${APP_BUNDLE} /Applications/"
