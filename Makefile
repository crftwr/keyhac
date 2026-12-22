VENV := .venv

# Same Windows detection as puikit's Makefile: Git Bash/MSYS2/Cygwin report
# MINGW/MSYS/CYGWIN via `uname -s`; native GNU Make ports without `uname`
# fall back to $(OS).
UNAME_S := $(shell uname -s 2>/dev/null)
ifneq (,$(findstring MINGW,$(UNAME_S))$(findstring MSYS,$(UNAME_S))$(findstring CYGWIN,$(UNAME_S)))
    IS_WINDOWS := 1
else ifeq ($(OS),Windows_NT)
    IS_WINDOWS := 1
endif

# --- Windows: stop when the Windows environment did not reach make ------------
# Git Bash (Git for Windows' own msys) starting MSYS2's make hands it almost
# none of the Windows environment. Two programs then take the current directory
# for the folder a variable should have named: gh writes .local/, and `py`
# (%LocalAppData%\Python) installs a whole Python into the checkout and points
# the user's registry entries and Start menu at it, dropping the others'
# (it happened in puikit on 2026-11-24).
ifeq ($(IS_WINDOWS),1)
ifeq ($(LOCALAPPDATA),)
$(error On Windows, run make from PowerShell, cmd or an MSYS2 shell, not from Git Bash. The Windows environment did not reach make (LOCALAPPDATA is empty))
endif
endif

# `py` never downloads a Python for a make target: not having one is an error.
export PYTHON_MANAGER_AUTOMATIC_INSTALL := false

ifeq ($(IS_WINDOWS),1)
    VENV_PYTHON := $(VENV)/Scripts/python.exe
    VENV_PIP := $(VENV)/Scripts/pip.exe
else
    VENV_PYTHON := $(VENV)/bin/python
    VENV_PIP := $(VENV)/bin/pip
endif

# The interpreter `make venv` builds $(VENV) on: the newest Python installed,
# and its free-threaded build (python3.NNt; py -X.Yt on Windows) when there is
# one, since the shipped apps embed a free-threaded Python and
# macos_app/build.sh bundles the framework $(VENV) was made from.
# FREE_THREADED=0 picks the regular build. Between two of the same kind a
# macOS framework build (python.org's) wins over a standalone one (uv's in
# ~/.local/bin), since the app bundles the framework. PYTHON=/path/to/python
# names one outright.
FREE_THREADED ?= 1
PYTHON ?=

ifeq ($(IS_WINDOWS),1)
# 'py' is called through cmd, only to learn the real interpreter's path:
# Python's install manager puts 'py' in WindowsApps as an App Execution Alias,
# and MSYS2's sh launching that alias directly never returns.
define FIND_PYTHON
best=$$(cmd //c py -c "import sys; print(sys.executable)" | tr -d '\r'); \
if [ -z "$$best" ]; then echo "Error: 'py' did not report a Python interpreter." >&2; exit 1; fi; \
if [ "$(FREE_THREADED)" != "0" ]; then \
	ver=$$("$$best" -c "import sys; print('%d.%d' % sys.version_info[:2])" | tr -d '\r'); \
	ft=$$(cmd //c py -$${ver}t -c "import sys; print(sys.executable)" 2>/dev/null | tr -d '\r'); \
	if [ -n "$$ft" ] && [ -x "$$ft" ]; then best=$$ft; \
	else echo "No free-threaded Python $$ver found; using the regular build" >&2; \
		echo "  (install it with 'py install $${ver}t', then 'make clean-venv' and 'make venv')" >&2; fi; \
fi
endef
else
define FIND_PYTHON
best=""; best_key=0; \
for dir in $$(echo "$$PATH" | tr ':' '\n'); do \
	for py in "$$dir"/python3.[0-9] "$$dir"/python3.[0-9][0-9] "$$dir"/python3.[0-9]t "$$dir"/python3.[0-9][0-9]t; do \
		[ -x "$$py" ] || continue; \
		key=$$("$$py" -c 'import sys, sysconfig; ft = bool(sysconfig.get_config_var("Py_GIL_DISABLED")); print(((sys.version_info[0]*100 + sys.version_info[1]) * 2 + (ft if "$(FREE_THREADED)" != "0" else 1 - ft)) * 2 + bool(sysconfig.get_config_var("PYTHONFRAMEWORK")))' 2>/dev/null) || continue; \
		if [ -n "$$key" ] && [ "$$key" -gt "$$best_key" ]; then best_key=$$key; best="$$py"; fi; \
	done; \
done; \
if [ -z "$$best" ]; then \
	best=$$(command -v python3) || { echo "Error: no python3 interpreter found in PATH" >&2; exit 1; }; \
	echo "No versioned python3.x found; falling back to python3" >&2; \
fi
endef
endif

EXTRAS := dev

# --- PuiKit source: PyPI by default, local editable checkout on opt-in --------
# PuiKit is released on PyPI, so `make venv` installs it from there by default.
# To develop against a local PuiKit checkout, set PUIKIT_DIR to its path — PuiKit
# is then installed *editable* from there (live edits, no reinstall). Declare it
# once, persistently, without editing this file, in either way:
#   * Makefile.local (gitignored):   PUIKIT_DIR = ../puikit
#   * or your environment:           export PUIKIT_DIR=../puikit
# venv / install then honour it. On demand, `make install-puikit` (re)installs
# PuiKit into an existing $(VENV) from whichever source PUIKIT_DIR selects right
# now — set it for editable, unset for the released PyPI build.
-include Makefile.local
PUIKIT_DIR ?=

# --- desktop-io source: the same two ways as PuiKit ---------------------------
# desktop-io (crftwr/desktop-io) is the desktop layer Keyhac is built on. Set
# DESKTOP_IO_DIR to a local checkout to install it editable from there, as for
# PuiKit; unset, it comes from PyPI. Until its first release it is on PyPI
# not at all, so set DESKTOP_IO_DIR (Makefile.local: DESKTOP_IO_DIR = ../desktop-io).
# `make install-desktop-io` switches an existing venv between the two.
DESKTOP_IO_DIR ?=

# Extra arguments for run targets, e.g. `make run ARGS="-d"`.
ARGS :=

# Sandbox config for testing without touching ~/.keyhac/config.py (which may
# still belong to keyhac-mac / keyhac-win). Created from the template on
# first run; git-ignored.
SANDBOX_CONFIG := .sandbox/config.py

# File-based stamp (same pattern as puikit): run/test targets auto-create the
# venv and install keyhac the first time, and re-install only when
# pyproject.toml changes.
VENV_STAMP := $(VENV)/.installed

.PHONY: help banner venv install install-puikit install-desktop-io check-venv test run run-debug run-sandbox echo caret-probe mac-focus-pass mac-focus-push-pass icons icons-check \
        test-vm run-vm release-test api-reference api-reference-check api-snapshot release-review check-docs fix-docs skill-bundle qa \
        clean clean-venv clean-macos clean-windows clean-windows-cache \
        tag release-github release-whl release-skill release-status build publish-testpypi \
        macos-app macos-dmg install-macos-dmg uninstall-macos-dmg release-macos-dmg \
        windows-app windows-zip install-windows-zip uninstall-windows-zip release-windows-zip \
        windows-msix windows-msixbundle install-windows-msix uninstall-windows-msix release-windows-msix

help:
	@echo "Keyhac 2 utility commands:"
	@echo "  make venv        - create the virtualenv and install keyhac ($(VENV)/) on the"
	@echo "                     newest Python, free-threaded when there is one"
	@echo "                     (FREE_THREADED=0 for the regular build)"
	@echo "  make install     - (re)install keyhac into the venv (editable, with dev deps)"
	@echo "  make install-puikit - (re)install PuiKit into the venv: editable from"
	@echo "                     PUIKIT_DIR if set, else the released build from PyPI"
	@echo "  make install-desktop-io - the same for desktop-io, with DESKTOP_IO_DIR"
	@echo "  make test        - run the engine test suite (no permissions needed)"
	@echo "  make test-vm GUEST=qa-win - the suite in a VM, desktop tests included"
	@echo "                     (PACKAGES=pypi: PuiKit and quality-loop from PyPI;"
	@echo "                     ARCH=arm64 with qa-win: under a native ARM64 Python)"
	@echo "  make run-vm GUEST=qa-mac  - this tree's Keyhac up in a VM, for a hand check"
	@echo "  make release-test - what a release is tested on: --host-only here, the"
	@echo "                     suite in every VM on PyPI packages"
	@echo "  make run         - run Keyhac with ~/.keyhac/config.py"
	@echo "  make run-debug   - run Keyhac with debug logging (key events, dispatch)"
	@echo "  make run-sandbox - run Keyhac with a sandbox config ($(SANDBOX_CONFIG)),"
	@echo "                     leaving ~/.keyhac/config.py alone"
	@echo "  make echo        - run the hook echo tool (platform layer only, never"
	@echo "                     consumes keys; use this first on a new machine/OS)"
	@echo "  make caret-probe - print what the front application reports for the caret"
	@echo "                     (popup placement, issue #118). Repeats for 20 seconds,"
	@echo "                     so start it, switch to the app under test and type."
	@echo "  make mac-focus-pass - (on macOS) print NSWorkspace's and the Accessibility"
	@echo "                     API's answers for which app is in front, side by side"
	@echo "                     (issue #45). Samples for a minute; switch apps while"
	@echo "                     it runs - the finding is in the transitions."
	@echo "  make mac-focus-push-pass - (on macOS) whether AXObserver notifications could"
	@echo "                     replace the per-key focus probe (issue #150). Drives a"
	@echo "                     throwaway window and posts Tab/F13 into it for ~2 min."
	@echo "  make icons       - regenerate the committed icon assets from art/*.svg"
	@echo "  make icons-check - verify the committed icon assets match the SVG masters"
	@echo "  make banner      - render doc/images/banner.svg to the GitHub Pages JPEGs (needs Chrome)"
	@echo "  make skill-bundle        - package the authoring skill for Claude Desktop upload"
	@echo "  make qa                  - quality-loop: every scenario in qa/scenarios against the"
	@echo "                             skill bundle, reported by an operator agent (CASE=n);"
	@echo "                             quit your own Keyhac first"
	@echo "  make api-reference       - regenerate doc/config-api.md + doc/action-api.md"
	@echo "  make api-reference-check - verify both match the docstrings"
	@echo "  make api-snapshot        - regenerate tests/data/api_snapshot.txt (refuses a"
	@echo "                             breaking change within a major version)"
	@echo "  make check-docs  - check the Japanese doc translations (missing, stale, links)"
	@echo "  make release-review - review the last tag..origin/main against CLAUDE.md's rules"
	@echo "  make fix-docs    - point translations' links at other translations, then check"
	@echo "  make clean       - remove build artifacts and caches (keeps $(VENV)/)"
	@echo "  make clean-venv  - remove the virtualenv"
	@echo ""
	@echo "  Run targets accept ARGS, e.g. make run-sandbox ARGS=-d"
	@echo "  PuiKit installs from PyPI by default; to develop against a local"
	@echo "  checkout, set PUIKIT_DIR (Makefile.local / env), e.g. PUIKIT_DIR=../puikit"
	@echo "  desktop-io the same, with DESKTOP_IO_DIR=../desktop-io"
	@echo "  macOS: the terminal app needs the Accessibility permission."
	@echo "  NOTE: quit Keyhac 1.x (keyhac-mac / keyhac-win) first - two keyboard"
	@echo "  hooks processing the same keys will conflict."
	@echo ""
	@echo "  App bundles:"
	@echo "  make macos-app / macos-dmg           - (on macOS)   build Keyhac.app / its DMG"
	@echo "  make windows-app / windows-zip       - (on Windows) build the bundle / its zip"
	@echo "                                         (ARCH=arm64 for these and the MSIX targets)"
	@echo "  make windows-msixbundle              - (on Windows) x64 + arm64 in one .msixbundle"
	@echo "  make windows-msix                    - (on Windows) pack the bundle as an unsigned"
	@echo "                                         MSIX (Store submission form; SIGN=1 to self-sign)"
	@echo "  make install-macos-dmg / install-windows-zip     - install the built artifact"
	@echo "  make install-windows-msix   - pack + self-sign, trust cert (elevates), install per-user"
	@echo "  make uninstall-macos-dmg / uninstall-windows-zip - remove that install"
	@echo "  make uninstall-windows-msix - remove the MSIX package + throwaway signing cert"
	@echo "  make clean-macos / clean-windows / clean-windows-cache"
	@echo ""
	@echo "  Release (one target per artifact; run in this order):"
	@echo "  make tag VERSION=x.y.z - bump __version__, commit, tag, push (no publishing)"
	@echo "  make release-github    - open the GitHub Release at that tag"
	@echo "  make release-whl       - upload sdist + wheel to PyPI, and to the Release"
	@echo "  make release-skill     - attach the AI authoring skill bundle to the Release"
	@echo "  make release-macos-dmg   - (on macOS)   attach Keyhac-<ver>-macos.dmg"
	@echo "  make release-windows-zip - (on Windows) attach the -win-x64 and -win-arm64 zips"
	@echo "  make release-windows-msix - (on Windows) submit the x64+arm64 .msixbundle to the Microsoft Store"
	@echo "  make release-status    - show which artifacts have landed so far"
	@echo "  Supporting: make build (sdist + wheel into dist/, also a tag gate),"
	@echo "  make publish-testpypi (rehearsal upload to TestPyPI)."

# The venv is made once, on the interpreter FIND_PYTHON picks; a changed
# pyproject.toml reinstalls into it rather than remaking it on whatever is
# newest by then. `make clean-venv venv` moves it to another Python.
$(VENV_STAMP): pyproject.toml $(if $(PUIKIT_DIR),$(PUIKIT_DIR)/pyproject.toml) \
               $(if $(DESKTOP_IO_DIR),$(DESKTOP_IO_DIR)/pyproject.toml)
	@if [ ! -x $(VENV_PYTHON) ]; then \
		best="$(PYTHON)"; \
		if [ -z "$$best" ]; then $(FIND_PYTHON); fi; \
		echo "Using $$best ($$("$$best" --version 2>&1)) to create $(VENV)..."; \
		"$$best" -m venv $(VENV) || exit 1; \
	fi
	$(VENV_PYTHON) -m pip install --upgrade pip
	$(VENV_PIP) install -e ".[$(EXTRAS)]"
	@# After Keyhac, not before: an editable checkout's metadata keeps the
	@# version it had when installed, so a raised puikit>= / desktop-io>= floor
	@# makes pip replace it with a release from PyPI. These put it back.
	@$(MAKE) install-puikit
	@$(MAKE) install-desktop-io
	@touch $(VENV_STAMP)

venv: $(VENV_STAMP)

install: $(VENV_STAMP)

# Guard: fail with a clear message instead of half-running against a missing venv.
check-venv:
	@if [ ! -x $(VENV_PYTHON) ]; then \
		echo "Error: $(VENV) not found. Run 'make venv' to create it first."; \
		exit 1; \
	fi

# Install PuiKit into $(VENV) from the source chosen by PUIKIT_DIR: a local
# editable checkout when PUIKIT_DIR is set (live edits, no reinstall), otherwise
# the released build from PyPI. Idempotent — skips the install when PuiKit is
# already present from the selected source (for PyPI, at a version the
# puikit>= pin accepts: an older one is upgraded, never kept). Run standalone to switch an existing
# venv between the two; also run automatically by venv / install.
install-puikit: check-venv
	@info=$$($(VENV_PIP) show puikit 2>/dev/null); \
	editloc=$$(echo "$$info" | sed -n 's/^Editable project location: //p'); \
	if [ -n "$(PUIKIT_DIR)" ]; then \
		if [ ! -d "$(PUIKIT_DIR)" ]; then \
			echo "Error: PuiKit not found at '$(PUIKIT_DIR)'. Set PUIKIT_DIR to your checkout."; \
			exit 1; \
		fi; \
		want=$$(cd "$(PUIKIT_DIR)" && pwd -P); \
		have=""; \
		[ -n "$$editloc" ] && [ -d "$$editloc" ] && have=$$(cd "$$editloc" && pwd -P); \
		if [ -n "$$have" ] && [ "$$have" = "$$want" ]; then \
			echo "PuiKit already editable from $$want; skipping."; \
		else \
			echo "Installing PuiKit (editable) from $(PUIKIT_DIR)..."; \
			$(VENV_PIP) install -e "$(PUIKIT_DIR)"; \
		fi; \
	else \
		req=$$($(VENV_PYTHON) -c 'import tomllib, pathlib; print(next(r for r in tomllib.loads(pathlib.Path("pyproject.toml").read_text())["project"]["dependencies"] if r.startswith("puikit")))'); \
		if [ -n "$$info" ] && [ -z "$$editloc" ] && \
		   $(VENV_PYTHON) -c 'import sys, importlib.metadata as m; from packaging.requirements import Requirement; sys.exit(not Requirement(sys.argv[1]).specifier.contains(m.version("puikit"), prereleases=True))' "$$req" 2>/dev/null; then \
			echo "PuiKit from PyPI already satisfies $$req; skipping."; \
		else \
			echo "Installing PuiKit ($$req) from PyPI..."; \
			$(VENV_PIP) install --force-reinstall --no-deps "$$req"; \
		fi; \
	fi

# desktop-io into $(VENV), as install-puikit does PuiKit: editable from
# DESKTOP_IO_DIR when set, otherwise the release pyproject.toml names, from PyPI.
install-desktop-io: check-venv
	@info=$$($(VENV_PIP) show desktop-io 2>/dev/null); \
	editloc=$$(echo "$$info" | sed -n 's/^Editable project location: //p'); \
	if [ -n "$(DESKTOP_IO_DIR)" ]; then \
		if [ ! -d "$(DESKTOP_IO_DIR)" ]; then \
			echo "Error: desktop-io not found at '$(DESKTOP_IO_DIR)'. Set DESKTOP_IO_DIR to your checkout."; \
			exit 1; \
		fi; \
		want=$$(cd "$(DESKTOP_IO_DIR)" && pwd -P); \
		have=""; \
		[ -n "$$editloc" ] && [ -d "$$editloc" ] && have=$$(cd "$$editloc" && pwd -P); \
		if [ -n "$$have" ] && [ "$$have" = "$$want" ]; then \
			echo "desktop-io already editable from $$want; skipping."; \
		else \
			echo "Installing desktop-io (editable) from $(DESKTOP_IO_DIR)..."; \
			$(VENV_PIP) install -e "$(DESKTOP_IO_DIR)"; \
		fi; \
	else \
		req=$$($(VENV_PYTHON) -c 'import tomllib, pathlib; print(next(r for r in tomllib.loads(pathlib.Path("pyproject.toml").read_text())["project"]["dependencies"] if r.startswith("desktop-io")))'); \
		if [ -n "$$info" ] && [ -z "$$editloc" ] && \
		   $(VENV_PYTHON) -c 'import sys, importlib.metadata as m; from packaging.requirements import Requirement; sys.exit(not Requirement(sys.argv[1]).specifier.contains(m.version("desktop-io"), prereleases=True))' "$$req" 2>/dev/null; then \
			echo "desktop-io from PyPI already satisfies $$req; skipping."; \
		else \
			echo "Installing desktop-io ($$req) from PyPI..."; \
			$(VENV_PIP) install --force-reinstall --no-deps "$$req"; \
		fi; \
	fi

test: $(VENV_STAMP)
	$(VENV_PYTHON) -m pytest

# The VMs (tools/vm.py, doc/dev/testing.md "In a VM"): GUEST= names one in
# ~/.config/quality-loop/guests.toml (qa-win, qa-mac, shared with XeFM).
# test-vm runs the suite with --desktop, ARGS= for pytest; PACKAGES=local (the
# default) stages this checkout's PuiKit and quality-loop, pypi installs them
# as pyproject.toml names them. run-vm starts this tree's Keyhac there for a
# hand check - desktop tests and hand checks happen in a VM, never here.
PACKAGES ?= local
# Which Windows architecture a Windows target builds and test-vm tests: x64 or arm64.
ARCH ?= x64
GUEST_CHECK = @test -n "$(GUEST)" || { echo "GUEST= names the VM (qa-win, qa-mac)"; exit 1; }

test-vm: $(VENV_STAMP)
	$(GUEST_CHECK)
	$(VENV_PYTHON) tools/vm.py test --packages $(PACKAGES) --arch $(ARCH) $(GUEST) $(ARGS)

run-vm: $(VENV_STAMP)
	$(GUEST_CHECK)
	$(VENV_PYTHON) tools/vm.py run $(GUEST)

# What a release is tested on (#316): the host runs only the tests of its own
# tooling (--host-only); the suite runs in every VM on PuiKit and quality-loop
# as PyPI has them - what a user's pip installs. One VM after another; the
# Windows VM twice, because its image's Python is x64 under emulation and native
# ARM64 ships too.
RELEASE_GUESTS ?= qa-mac qa-win

release-test: $(VENV_STAMP)
	$(VENV_PYTHON) -m pytest --host-only
	@for guest in $(RELEASE_GUESTS); do \
		$(VENV_PYTHON) tools/vm.py test --packages pypi $$guest || exit 1; \
	done
	$(VENV_PYTHON) tools/vm.py test --packages pypi --arch arm64 qa-win
	@echo "release-test: passed on the host's tooling and in $(RELEASE_GUESTS)"

run: $(VENV_STAMP)
	$(VENV_PYTHON) -m keyhac $(ARGS)

run-debug: $(VENV_STAMP)
	$(VENV_PYTHON) -m keyhac -d $(ARGS)

run-sandbox: $(VENV_STAMP)
	@mkdir -p $(dir $(SANDBOX_CONFIG))
	$(VENV_PYTHON) -m keyhac --config $(SANDBOX_CONFIG) $(ARGS)

echo: $(VENV_STAMP)
	$(VENV_PYTHON) tools/hook_echo.py

# Only the application *in front* can answer where its caret is, and this
# terminal is in front while make runs - so it repeats rather than printing
# once, giving you the time to switch to the application under test and click
# into a field. ARGS passes the rest through (--survey, or another --repeat,
# which wins over the one here).
caret-probe: $(VENV_STAMP)
	$(VENV_PYTHON) tools/caret_probe.py --repeat 20 $(ARGS)

# Two answers to "which application is in front" that get_focus() combines
# without cross-checking. Like caret-probe this needs the operator to move
# around while it runs: a divergence, if there is one, lives in the moment
# after a switch.
mac-focus-pass: $(VENV_STAMP)
	$(VENV_PYTHON) tools/mac_focus_pass.py $(ARGS)

# Issue #150: could focus changes be pushed (AXObserver) instead of polled?
# Takes the focus and posts keys into its own throwaway window; ARGS='--watch
# 120 --only-watch' instead follows real applications while you use them.
mac-focus-push-pass: $(VENV_STAMP)
	$(VENV_PYTHON) tools/mac_focus_push_pass.py $(ARGS)

# GitHub Pages banner.  doc/images/banner.svg is the source; link previews
# ignore SVG in og:image, so the site serves JPEGs rendered from it (headless
# Chrome + sips, macOS).  The JPEGs are committed.
banner:
	python3 tools/render_banner.py

# The generated icon assets are committed; `icons` regenerates them from the
# SVG masters, `icons-check` verifies the two have not drifted.
icons: $(VENV_STAMP)
	$(VENV_PYTHON) tools/make_icons.py

icons-check: $(VENV_STAMP)
	$(VENV_PYTHON) tools/make_icons.py --check

# doc/config-api.md is generated from the docstrings and committed, on the
# same terms as the icon assets above: `api-reference` regenerates it,
# `api-reference-check` fails if the committed file and the source have drifted.
#
# lazydocs is documentation tooling, not needed to run or develop Keyhac, so it
# is installed on demand here rather than sitting in the dev extras - the same
# call the `build` target makes for build/twine.
# The authoring skill has to be a zip before Claude Desktop will take it
# (Settings -> Skills -> Add -> Upload skill).
skill-bundle: $(VENV_STAMP)
	$(VENV_PYTHON) tools/build_skill_bundle.py

# --- quality-loop: the scenarios in qa/, run against the skill bundle ---------------
#
#   make qa                          every scenario that needs no screen of yours
#   make qa CASE=11                  one scenario (CASE="11 12" for several)
#
# `quality-loop run --foreground`: qa/quality-loop.toml names qa/run.py as the
# adapter. Without --foreground a run goes to the background and
# `quality-loop watch` follows it. Rooms are built in cleanroom/ (gitignored);
# FINDINGS.md beside them is the result. The run's Keyhac lives in a home of
# its own (a temp directory): your ~/.keyhac is never touched, and your Keyhac
# has to be quit for the length of a run.
qa: $(VENV_STAMP)
	$(VENV_PYTHON) -m quality_loop run --foreground $(CASE) $(ARGS)

api-reference: $(VENV_STAMP)
	@$(VENV_PIP) install --quiet lazydocs
	$(VENV_PYTHON) tools/generate_api_reference.py

api-reference-check: $(VENV_STAMP)
	@$(VENV_PIP) install --quiet lazydocs
	$(VENV_PYTHON) tools/generate_api_reference.py --check

# The public API, held still (#278). tests/test_api_snapshot.py fails on any
# difference; regenerating the file is the deliberate step.
api-snapshot: $(VENV_STAMP)
	$(VENV_PYTHON) tools/api_snapshot.py --write

# What is about to ship, against CLAUDE.md's rules: the mechanical ones as
# findings, the judgment calls as pointers (tools/release_review.py). Reports
# only; the keyhac-release skill runs it before tagging. ARGS= takes --base /
# --head.
release-review: $(VENV_STAMP)
	@$(VENV_PIP) install --quiet lazydocs
	git fetch -q origin
	$(VENV_PYTHON) tools/release_review.py $(ARGS)

# The Japanese translations of README.md and doc/*.md (#283): missing, stale,
# or linking to an English page that has a translation. See
# doc/dev/TRANSLATION.md.
check-docs: $(VENV_STAMP)
	$(VENV_PYTHON) tools/check_translations.py

fix-docs: $(VENV_STAMP)
	$(VENV_PYTHON) tools/check_translations.py --fix

# `clean` sweeps everything a plain `make` rebuilds from the checkout — the
# Python build tree plus both app-bundle build dirs. Kept out on purpose
# (restoring them needs the network): the venv and the CPython-embeddable
# download cache; `clean` names both so "everything" is one command away.
clean: clean-macos clean-windows
	rm -rf build dist *.egg-info
	rm -f README.pypi.md
	find . -name __pycache__ -type d -not -path "./$(VENV)/*" -exec rm -rf {} +
	rm -rf .pytest_cache
	@echo ""
	@echo "Cleaned. Kept (each needs the network to restore — remove explicitly):"
	@echo "  $(VENV)/               -> make clean-venv"
	@echo "  windows_app/.cache/   -> make clean-windows-cache"

# Kept out of `clean`: restoring the venv needs the network.
clean-venv:
	rm -rf $(VENV)

# ============================================================================
# Packaging / Release Targets  (structure ported from XeFM's Makefile)
# ============================================================================
# Releasing is one target per artifact, each independently runnable:
#
#   make tag VERSION=x.y.z     any machine  bump __version__, commit, tag, push
#   make release-github        any machine  open the GitHub Release at that tag
#   make release-whl           any machine  sdist + wheel -> PyPI (+ the Release)
#   make release-skill         any machine  the AI authoring skill -> the Release
#   make release-status        any machine  what has landed so far
#
#   make release-macos-dmg     macOS        Keyhac-<ver>-macos.dmg -> the Release
#   make release-windows-zip   Windows      Keyhac-<ver>-win-x64.zip, -win-arm64.zip -> the Release
#   make release-windows-msix  Windows      Keyhac-<ver>.0.msixbundle -> the Microsoft Store
#
# Order matters only twice: `tag` first (everything else names the tag it
# creates), then `release-github` (the release-<artifact> targets upload into
# the Release it opens). The release-<artifact> targets are peers — they run in
# any order, on their own machine, because the artifacts build on different
# platforms. Each one builds its artifact if it is missing, re-checks the
# preconditions, and uploads with --clobber, so re-running any of them is safe.
#
# release-windows-msix is the odd one out: it publishes to the Microsoft Store,
# not the GitHub Release, so it needs no `release-github` — and it always
# repacks rather than reusing an existing package, since the Store rejects a
# resubmitted package version anyway (each submission must be strictly higher).
#
# The version's single source of truth is keyhac/__init__.py's __version__;
# pyproject.toml derives it (dynamic version = attr) and the M5 bundle
# builders will extract that same literal. KEYHAC_VERSION below reads it the
# same way, so every release-* target acts on the release the checkout is
# actually on — only `tag` takes a VERSION=. Override it on the others to
# target a different release (e.g. re-uploading an asset for an older tag).
KEYHAC_VERSION := $(if $(VERSION),$(VERSION),$(shell sed -nE 's/^__version__[[:space:]]*=[[:space:]]*"([^"]+)".*/\1/p' keyhac/__init__.py 2>/dev/null | head -1))

# Guards shared by the release-* targets, kept in one place so they cannot
# drift into checking different things. Used as $(call ...) inside a recipe;
# each expands to a single multi-line shell test.
#
# check_gh:             a resolvable version and a usable `gh`.
# check_release_exists: the above, plus the GitHub Release to upload into.
define check_gh
test -n "$(KEYHAC_VERSION)" || { echo "ERROR: could not determine version; pass VERSION=x.y.z"; exit 1; }; \
command -v gh >/dev/null 2>&1 || { echo "ERROR: 'gh' not found. Install the GitHub CLI first."; exit 1; }; \
gh auth status >/dev/null 2>&1 || { echo "ERROR: 'gh' is not authenticated. Run 'gh auth login'."; exit 1; }
endef

define check_release_exists
$(check_gh); \
gh release view v$(KEYHAC_VERSION) >/dev/null 2>&1 || { \
	echo "ERROR: GitHub Release v$(KEYHAC_VERSION) does not exist."; \
	echo "       Open it first with 'make release-github'."; \
	exit 1; \
}
endef

# --- tag: the one target that changes the version ---------------------------
# Usage: make tag VERSION=2.0.0a1
#
# Pure version + git work: bump __version__, commit, tag, push. It publishes
# nothing and needs no `gh` and no PyPI token — the release-* targets do the
# publishing, each with its own toolchain and credentials.
#
# release_preflight.py runs FIRST and aborts before any mutation if the tree
# is dirty, the version is stale, or the tag exists — so a failed precondition
# never leaves a half-cut release. The test suite must pass before anything is
# built.
#
# `make build` runs before the pushes purely as a gate: it proves the sdist
# and wheel build and pass `twine check` while the tag is still local and
# retractable. It also leaves dist/ ready for `make release-whl`.
tag: $(VENV_STAMP)
	@test -n "$(VERSION)" || { echo "ERROR: set VERSION, e.g. make tag VERSION=2.0.0a1"; exit 1; }
	$(VENV_PYTHON) tools/release_preflight.py "$(VERSION)"
	@$(MAKE) --no-print-directory release-test
	$(VENV_PYTHON) tools/bump_version.py "$(VERSION)"
	git add keyhac/__init__.py
	git commit -m "Releasing $(VERSION)"
	git tag -a v$(VERSION) -m "$(VERSION)"
	$(MAKE) build
	git push
	git push origin v$(VERSION)
	@echo ""
	@echo "Tagged $(VERSION): commit + tag v$(VERSION), both pushed"
	@echo "Next:"
	@echo "  make release-github          # open the GitHub Release at v$(VERSION)"
	@echo "  make release-whl             # sdist + wheel -> PyPI"

# --- release-github: open the Release the artifacts upload into -------------
# Reads the version from the checkout, so the usual path is `make tag` then
# `make release-github` with no arguments. --verify-tag refuses to invent a
# tag GitHub does not already have, which is why `tag` pushes it first.
#
# Idempotent on purpose: an existing Release is reported and left alone rather
# than erroring, so re-running the pipeline from the top costs nothing.
release-github:
	@$(call check_gh)
	@git ls-remote --exit-code --tags origin "v$(KEYHAC_VERSION)" >/dev/null 2>&1 || { \
		echo "ERROR: tag v$(KEYHAC_VERSION) is not on origin."; \
		echo "       Push it with 'make tag VERSION=$(KEYHAC_VERSION)' (or 'git push origin v$(KEYHAC_VERSION)')."; \
		exit 1; \
	}
	@if gh release view v$(KEYHAC_VERSION) >/dev/null 2>&1; then \
		echo "GitHub Release v$(KEYHAC_VERSION) already exists; leaving it as is."; \
	else \
		gh release create v$(KEYHAC_VERSION) --title "v$(KEYHAC_VERSION)" --generate-notes --verify-tag && \
		echo "Opened GitHub Release v$(KEYHAC_VERSION)"; \
	fi

# --- The Python distributions -----------------------------------------------
# `build` and `twine` are release-time tooling, not needed to run or develop
# Keyhac, so they are installed on demand here rather than sitting in the dev
# extras. Invoked as `python -m ...` (not the venv's console scripts) so the
# same recipe works on Windows, where those scripts live in Scripts/ and end
# in .exe.
# The PyPI long description (README.pypi.md) is generated here on the fly and
# never committed: README.md keeps repo-relative image/link targets for GitHub,
# and gen_pypi_readme.py rewrites them to version-tagged GitHub URLs so they
# render on the PyPI page. `twine check --strict` promotes twine's
# "description missing" warning to a failure, so a build that somehow skipped
# generation can never upload an empty description.
build: $(VENV_STAMP)
	@echo "Building sdist + wheel..."
	@$(VENV_PIP) install --quiet build twine
	rm -rf dist build *.egg-info
	$(VENV_PYTHON) tools/gen_pypi_readme.py
	$(VENV_PYTHON) -m build
	$(VENV_PYTHON) -m twine check --strict dist/*

# The safe rehearsal for release-whl: same build and upload path, but a bad
# TestPyPI version costs nothing. Deliberately NOT named release-* — it needs
# neither a tag nor a GitHub Release and publishes nothing permanent, so it is
# a pre-release smoke test rather than a step of the pipeline. Depends on
# `build` (not on the file target below) so it always builds fresh.
publish-testpypi: build
	$(VENV_PYTHON) -m twine upload -r testpypi dist/*

# The filenames setuptools gives the sdist + wheel, derived from the same
# version literal as KEYHAC_VERSION. Naming them explicitly (rather than
# globbing dist/*) means a stale artifact left from an earlier version can
# never be swept into an upload.
PYPI_SDIST := dist/keyhac-$(KEYHAC_VERSION).tar.gz
PYPI_WHEEL := dist/keyhac-$(KEYHAC_VERSION)-py3-none-any.whl

# File target so release-whl builds the distributions on demand when they are
# missing (e.g. after `make clean`). `make build` wipes dist/ and writes both
# files, so the sdist alone is enough of a prerequisite to trigger it; the
# recipe below then asserts the wheel landed too. Existing artifacts are NOT
# rebuilt — publishing the exact bytes that were verified is the point.
$(PYPI_SDIST):
	@echo "Python distributions for $(KEYHAC_VERSION) not found; building them first..."
	@$(MAKE) build

# --- release-whl: publish the Python distributions --------------------------
# Uploads BOTH the sdist and the wheel — the target is named for the headline
# artifact, not the whole payload.
#
# A PyPI version can never be re-uploaded, so this refuses to publish a build
# that is not the tagged one: HEAD must sit exactly on vX.Y.Z. `make tag`
# leaves the checkout there, so the usual path is `make tag` then
# `make release-whl`; publishing an older release means checking out its tag
# first.
#
# Also attaches both files to the GitHub Release, so the release page lists
# every artifact. --clobber replaces same-named assets on a re-run.
# Prereqs: a [pypi] token in ~/.pypirc and an authenticated `gh`.
release-whl: $(PYPI_SDIST)
	@$(call check_release_exists)
	@git rev-parse -q --verify "v$(KEYHAC_VERSION)^{commit}" >/dev/null || { \
		echo "ERROR: tag v$(KEYHAC_VERSION) not found locally. Cut it with 'make tag VERSION=$(KEYHAC_VERSION)' or fetch it."; \
		exit 1; \
	}
	@test "$$(git rev-parse HEAD)" = "$$(git rev-parse "v$(KEYHAC_VERSION)^{commit}")" || { \
		echo "ERROR: HEAD is not at tag v$(KEYHAC_VERSION); the upload would not match the tag."; \
		echo "       Check the tag out first: git checkout v$(KEYHAC_VERSION)"; \
		exit 1; \
	}
	@# Both files, not just the sdist that triggered the build: a VERSION= override
	@# that disagrees with __version__ builds different filenames entirely, and
	@# this is where that shows up as a clear error instead of a twine traceback.
	@for f in "$(PYPI_SDIST)" "$(PYPI_WHEEL)"; do \
		test -f "$$f" || { echo "ERROR: $$f missing; run 'make build' from a checkout at v$(KEYHAC_VERSION)."; exit 1; }; \
	done
	@echo "Uploading $(notdir $(PYPI_SDIST)) + $(notdir $(PYPI_WHEEL)) to PyPI..."
	$(VENV_PYTHON) -m twine upload "$(PYPI_SDIST)" "$(PYPI_WHEEL)"
	gh release upload v$(KEYHAC_VERSION) "$(PYPI_SDIST)" "$(PYPI_WHEEL)" --clobber
	@echo "Published $(KEYHAC_VERSION) to PyPI and attached both distributions to release v$(KEYHAC_VERSION)"

# --- release-skill: the authoring skill, where a user can reach it -----------
# `make skill-bundle` needs the Makefile and tools/, and neither ships: the
# sdist prunes tools and the wheel names its packages explicitly. So without
# this target the only people who can obtain the bundle are the people who
# already have the repository, and doc/ai-integration.md would be describing a
# developer step as if it were the user's download.
release-skill: skill-bundle
	@$(call check_release_exists)
	@# Version-specific, not dist/keyhac-*-skill.zip: the bundles carry their
	@# version in the name now, so a glob without it uploads every older one
	@# still sitting in dist/ alongside this release's.
	gh release upload v$(KEYHAC_VERSION) dist/keyhac-$(KEYHAC_VERSION)-skill.zip --clobber
	@echo "Attached the skill bundle to release v$(KEYHAC_VERSION)"

# --- release-status: read-only progress check -------------------------------
# The one place to see which artifacts have landed for the version the
# checkout is on.
release-status:
	@test -n "$(KEYHAC_VERSION)" || { echo "ERROR: could not determine version; pass VERSION=x.y.z"; exit 1; }
	@echo "Release v$(KEYHAC_VERSION):"
	@# Asset names only: gh renders JSON numbers in Go's default float format, so
	@# {{.size}} would print sizes as 8.8917854e+07.
	@gh release view v$(KEYHAC_VERSION) --json assets \
		--template '{{range .assets}}  GitHub asset: {{.name}}{{"\n"}}{{end}}' \
		2>/dev/null || echo "  (no GitHub Release yet — run 'make release-github')"
	@# Through certifi's CA bundle rather than the interpreter's default store:
	@# a python.org build whose Install Certificates.command was never run
	@# cannot verify pypi.org, and this reported that as "unknown" - which
	@# reads as "not published" at exactly the moment you are checking whether
	@# it is. certifi is already here (twine depends on it); no certifi falls
	@# back to the default rather than failing.
	@$(VENV_PYTHON) -c "import json,ssl,urllib.request as u,importlib.util as il; \
		v='$(KEYHAC_VERSION)'; \
		ctx=ssl.create_default_context(cafile=__import__('certifi').where()) \
			if il.find_spec('certifi') else None; \
		d=json.load(u.urlopen('https://pypi.org/pypi/keyhac/json', context=ctx)); \
		print('  PyPI: ' + ('published' if v in d['releases'] else 'NOT published'))" \
		2>/dev/null || echo "  PyPI: could not be checked (no venv, or no network)"
	@# Called out by name rather than left to be spotted among the asset lines:
	@# its absence is the one that fails quietly. Without it there is no way for
	@# a user to obtain the authoring skill at all, and connecting the endpoint
	@# without the skill produces actions full of sleep and screen coordinates
	@# rather than an error anyone would notice.
	@attached=$$(gh release view v$(KEYHAC_VERSION) --json assets --jq '.assets[].name' 2>/dev/null \
		| grep -cE '^keyhac-(.*-)?$(KEYHAC_VERSION)-skill\.zip$$'); \
	expected=$$(ls -d keyhac/skills/*/ | wc -l | tr -d ' '); \
	if [ "$$attached" = "$$expected" ]; then \
		echo "  Skill bundles: $$attached of $$expected attached"; \
	else \
		echo "  Skill bundles: $$attached of $$expected - run 'make release-skill'"; \
	fi

# ============================================================================
# macOS App Bundle Targets
# ============================================================================
# Delegate to macos_app/build.sh (launcher compile, Python.framework embed,
# signing/notarization via macos_app/signing.env) and create_dmg.sh.

macos-app: $(VENV_STAMP)
	@echo "Building macOS application bundle..."
	@cd macos_app && ./build.sh

macos-dmg: macos-app
	@echo "Creating DMG installer..."
	@cd macos_app && ./create_dmg.sh

# Everything macos_app/build/ holds, which is more than `macos-app` wrote: the
# .app and its compiled executable, plus the DMG from macos-dmg and any mount
# point install-macos-dmg left. Hence clean-macos, not clean-macos-app.
clean-macos:
	@echo "Cleaning macOS build artifacts (.app, executable, DMG)..."
	@rm -rf macos_app/build/
	@echo "macOS build artifacts removed"

# Filename mirrors create_dmg.sh's own naming (Keyhac-<version>-macos.dmg),
# derived from the same version literal as KEYHAC_VERSION, so the two agree.
MACOS_DMG := macos_app/build/Keyhac-$(KEYHAC_VERSION)-macos.dmg

# File target so release-macos-dmg / install-macos-dmg build the DMG on demand
# when it is missing (e.g. after 'make clean-macos'). An existing DMG is NOT
# rebuilt, so re-uploading stays fast and never re-runs notarization; run
# 'make macos-dmg' to force a fresh one.
$(MACOS_DMG):
	@echo "DMG not found at $@; building it first..."
	@$(MAKE) macos-dmg

# Attach the signed/notarized DMG to the GitHub Release for this version. Kept
# separate from `macos-dmg` on purpose: building a DMG is a local operation you
# may do many times, uploading publishes it. The Release must already exist
# ('make release-github'). --clobber replaces an asset of the same name.
# Prereq: an authenticated `gh` (gh auth login).
release-macos-dmg: $(MACOS_DMG)
	@$(call check_release_exists)
	@echo "Uploading $(MACOS_DMG) to GitHub Release v$(KEYHAC_VERSION)..."
	gh release upload v$(KEYHAC_VERSION) "$(MACOS_DMG)" --clobber
	@echo "Uploaded $(notdir $(MACOS_DMG)) to release v$(KEYHAC_VERSION)"

# --- install-macos-dmg: install what we actually ship ------------------------
# Installs from the DMG rather than from macos_app/build/Keyhac.app on purpose:
# the DMG is the exact bytes a user downloads, signed and stapled as a
# container, so a packaging, signing or notarization mistake surfaces here
# instead of after the release. Builds the DMG first if it is missing.
#
# /Applications is group-writable by admin users, so no sudo is needed.
# Override the destination with MACOS_INSTALL_DIR=~/Applications.
MACOS_INSTALL_DIR ?= /Applications

# zsh does not expand the tilde in `make MACOS_INSTALL_DIR=~/Applications`
# (that needs magic_equal_subst, off by default), so it arrives here intact and
# would fail the existence check below with a confusing message. `override` is
# required: a command-line assignment otherwise wins over this one.
override MACOS_INSTALL_DIR := $(patsubst ~/%,$(HOME)/%,$(MACOS_INSTALL_DIR))

# Mounted inside macos_app/build/ (gitignored, and where create_dmg.sh already
# stages) rather than /Volumes, so a stale mount point can never collide with a
# DMG the user opened in Finder.
MACOS_DMG_MOUNT := macos_app/build/dmg_mount

install-macos-dmg: $(MACOS_DMG)
	@test -d "$(MACOS_INSTALL_DIR)" || { echo "ERROR: $(MACOS_INSTALL_DIR) does not exist."; exit 1; }
	@test -w "$(MACOS_INSTALL_DIR)" || { \
		echo "ERROR: $(MACOS_INSTALL_DIR) is not writable."; \
		echo "       Re-run under sudo, or install per-user with MACOS_INSTALL_DIR=~/Applications."; \
		exit 1; \
	}
	@rm -rf "$(MACOS_DMG_MOUNT)"
	@mkdir -p "$(MACOS_DMG_MOUNT)"
	@echo "Mounting $(notdir $(MACOS_DMG))..."
	@# One shell line so the trap that unmounts survives to the end, however the
	@# copy turns out — an orphaned mount would break every later run.
	@hdiutil attach "$(MACOS_DMG)" -nobrowse -readonly -quiet -mountpoint "$(MACOS_DMG_MOUNT)" || { \
		echo "ERROR: could not mount $(MACOS_DMG)"; rmdir "$(MACOS_DMG_MOUNT)" 2>/dev/null; exit 1; \
	}; \
	trap 'hdiutil detach "$(MACOS_DMG_MOUNT)" -quiet >/dev/null 2>&1' EXIT; \
	test -d "$(MACOS_DMG_MOUNT)/Keyhac.app" || { echo "ERROR: Keyhac.app not found inside the DMG"; exit 1; }; \
	echo "Installing Keyhac.app to $(MACOS_INSTALL_DIR)..."; \
	rm -rf "$(MACOS_INSTALL_DIR)/Keyhac.app"; \
	cp -R "$(MACOS_DMG_MOUNT)/Keyhac.app" "$(MACOS_INSTALL_DIR)/"
	@rmdir "$(MACOS_DMG_MOUNT)" 2>/dev/null || true
	@echo "Installed $(MACOS_INSTALL_DIR)/Keyhac.app"
	@echo "NOTE: grant the Accessibility permission on first launch (System"
	@echo "Settings > Privacy & Security > Accessibility)."

# Removes what install-macos-dmg put there — the app bundle only, never the
# containing directory. No DMG prerequisite on purpose: uninstalling must work
# after 'make clean-macos'. Set the same MACOS_INSTALL_DIR you installed with.
#
# An absent install is reported, not an error: re-running an uninstall should
# converge on "not installed" rather than fail the second time.
uninstall-macos-dmg:
	@if [ ! -e "$(MACOS_INSTALL_DIR)/Keyhac.app" ]; then \
		echo "Not installed: $(MACOS_INSTALL_DIR)/Keyhac.app"; \
	elif [ ! -w "$(MACOS_INSTALL_DIR)" ]; then \
		echo "ERROR: $(MACOS_INSTALL_DIR) is not writable."; \
		echo "       Re-run under sudo, or pass the MACOS_INSTALL_DIR you installed with."; \
		exit 1; \
	else \
		rm -rf "$(MACOS_INSTALL_DIR)/Keyhac.app"; \
		echo "Removed $(MACOS_INSTALL_DIR)/Keyhac.app"; \
	fi

# ============================================================================
# Windows App Bundle Targets
# ============================================================================
# Delegate to windows_app/build.ps1 (PowerShell). Only meaningful on Windows.

# The built bundle's launcher; its presence marks a complete bundle. Targets
# that only *consume* the bundle depend on this file target so it is built on
# demand if missing (e.g. after 'make clean-windows') instead of failing deep
# inside a packaging script. It also rebuilds when any bundled input is newer,
# which stops a packaging target from silently shipping a stale .exe.
# 'make windows-app' still forces an unconditional rebuild.
WINDOWS_APP_BUNDLE_x64 := windows_app/build/Keyhac/Keyhac.exe
WINDOWS_APP_BUNDLE_arm64 := windows_app/build/arm64/Keyhac/Keyhac.exe
WINDOWS_APP_BUNDLE := $(WINDOWS_APP_BUNDLE_$(ARCH))

# Inputs compiled or copied into the bundle. keyhac.ico is here because it is
# compiled into Keyhac.exe as a resource, so an icon change has to reach the
# .exe. All wildcarded so a missing optional input expands to nothing rather
# than a "no rule to make target" error.
#
# PuiKit and desktop-io are deliberately absent: they ship in the bundle but
# come from outside this tree, so changes there still need an explicit
# 'make windows-app'. The
# venv stamp is a prerequisite instead, so a pyproject.toml change (a raised
# puikit>= pin) refreshes the venv before the bundle copies from it, and
# tools/collect_dependencies.py fails the build if the venv still falls short.
WINDOWS_APP_SOURCES := $(wildcard windows_app/src/*.c) \
                       $(wildcard windows_app/resources/Keyhac.rc) \
                       $(wildcard windows_app/resources/Keyhac.manifest) \
                       $(wildcard keyhac/ui/assets/keyhac.ico) \
                       $(wildcard keyhac/*.py) \
                       $(wildcard keyhac/core/*.py) \
                       $(wildcard keyhac/platform/*.py) \
                       $(wildcard keyhac/platform/win/*.py) \
                       $(wildcard keyhac/ui/*.py)

$(WINDOWS_APP_BUNDLE_x64): $(WINDOWS_APP_SOURCES) $(VENV_STAMP)
	@echo "Windows x64 app bundle missing or stale; building it first..."
	@powershell -ExecutionPolicy Bypass -File windows_app/build.ps1 -Arch x64

$(WINDOWS_APP_BUNDLE_arm64): $(WINDOWS_APP_SOURCES) $(VENV_STAMP)
	@echo "Windows arm64 app bundle missing or stale; building it first..."
	@powershell -ExecutionPolicy Bypass -File windows_app/build.ps1 -Arch arm64

windows-app: $(VENV_STAMP)
	@echo "Building Windows application bundle ($(ARCH))..."
	@powershell -ExecutionPolicy Bypass -File windows_app/build.ps1 -Arch $(ARCH)

# Named for the artifact it produces, matching macos-dmg on the macOS side.
windows-zip: $(VENV_STAMP)
	@echo "Building Windows application bundle ($(ARCH), + zip)..."
	@powershell -ExecutionPolicy Bypass -File windows_app/build.ps1 -Arch $(ARCH) -Zip

# Filename mirrors build.ps1's own naming (Keyhac-<version>-win-x64.zip, -win-arm64), derived
# from the same version literal as KEYHAC_VERSION, so the two cannot drift.
WINDOWS_ZIP_x64 := windows_app/build/Keyhac-$(KEYHAC_VERSION)-win-x64.zip
WINDOWS_ZIP_arm64 := windows_app/build/Keyhac-$(KEYHAC_VERSION)-win-arm64.zip
WINDOWS_ZIP := $(WINDOWS_ZIP_$(ARCH))

# File target so the upload/install builds the zip on demand when it is missing
# (e.g. after 'make clean-windows'). An existing zip is NOT rebuilt; run
# 'make windows-zip' to force a fresh one.
$(WINDOWS_ZIP_x64):
	@echo "Windows zip not found at $@; building it first..."
	@$(MAKE) windows-zip ARCH=x64

$(WINDOWS_ZIP_arm64):
	@echo "Windows zip not found at $@; building it first..."
	@$(MAKE) windows-zip ARCH=arm64

# Attach both portable zips to the GitHub Release for this version. They are
# unsigned, so Windows shows the usual Mark-of-the-Web / SmartScreen prompt.
# Prereq: an authenticated `gh` (gh auth login).
release-windows-zip: $(WINDOWS_ZIP_x64) $(WINDOWS_ZIP_arm64)
	@$(call check_release_exists)
	@echo "Uploading the Windows zips to GitHub Release v$(KEYHAC_VERSION)..."
	gh release upload v$(KEYHAC_VERSION) "$(WINDOWS_ZIP_x64)" "$(WINDOWS_ZIP_arm64)" --clobber
	@echo "Uploaded $(notdir $(WINDOWS_ZIP_x64)) and $(notdir $(WINDOWS_ZIP_arm64)) to release v$(KEYHAC_VERSION)"

# --- install-windows-zip: install what we actually ship ---------------------
# The counterpart of install-macos-dmg: expands the portable zip a user would
# download, rather than copying windows_app/build/Keyhac/, so a truncated or
# incomplete zip is caught here instead of by the first person to download it.
#
# Per-user by default (%LOCALAPPDATA%\Programs\Keyhac), so no UAC prompt.
# Override with WINDOWS_INSTALL_DIR='C:\Program Files\Keyhac' (needs an
# elevated shell). The expand/replace/verify logic lives in install_zip.ps1.
WINDOWS_INSTALL_DIR ?=

install-windows-zip: $(WINDOWS_ZIP)
	@echo "Installing Keyhac from $(notdir $(WINDOWS_ZIP))..."
	@powershell -ExecutionPolicy Bypass -File windows_app/install_zip.ps1 \
		-Zip "$(WINDOWS_ZIP)" $(if $(WINDOWS_INSTALL_DIR),-InstallDir "$(WINDOWS_INSTALL_DIR)")

# Removes what install-windows-zip put there. No zip prerequisite on purpose —
# deleting an install must not depend on being able to rebuild the artifact it
# came from. Set the same WINDOWS_INSTALL_DIR you used.
uninstall-windows-zip:
	@powershell -ExecutionPolicy Bypass -File windows_app/install_zip.ps1 \
		-Uninstall $(if $(WINDOWS_INSTALL_DIR),-InstallDir "$(WINDOWS_INSTALL_DIR)")

# --- MSIX (Microsoft Store / winget) packaging ------------------------------
# Wraps the built bundle into an .msix; builds the bundle first if it is missing.
#
# UNSIGNED by default, because that is the form Partner Center wants: Microsoft
# re-signs the package during certification, which is what makes Store signing
# free and SmartScreen-warning-free. Self-signing is only useful for sideloading
# on the dev box, so it is opt-in via SIGN=1 -- and 'install-windows-msix'
# below passes it for you.
#
# Identity values come from the gitignored windows_app/store.env (copy
# store.env.example); without it the pack falls back to a Keyhac.Prototype
# identity that sideloads fine but cannot be submitted.
windows-msix: $(WINDOWS_APP_BUNDLE)
	@echo "Packaging Windows app as MSIX$(if $(SIGN), (self-signed, local testing), (unsigned, Store submission))..."
	@powershell -ExecutionPolicy Bypass -File windows_app/build_msix.ps1 -Arch $(ARCH) $(if $(SIGN),-Sign)

# Both architectures in one .msixbundle: one Store listing, and the Store
# delivers the payload that matches the device.
windows-msixbundle: $(WINDOWS_APP_BUNDLE_x64) $(WINDOWS_APP_BUNDLE_arm64)
	@powershell -ExecutionPolicy Bypass -File windows_app/build_msix.ps1 -Arch x64
	@powershell -ExecutionPolicy Bypass -File windows_app/build_msix.ps1 -Arch arm64
	@powershell -ExecutionPolicy Bypass -File windows_app/build_msix.ps1 -Bundle $(if $(SIGN),-Sign)

# Trust the self-signed cert (self-elevates via UAC) then install per-user.
#
# Always re-packs with -Sign first rather than reusing whatever .msix is on
# disk: both this and 'windows-msix' write the same
# build\Keyhac-<version>-<arch>.msix, so an unsigned pack may have overwritten a
# signed one. Add-AppxPackage cannot install an unsigned package, so packing
# here is what guarantees the artifact it installs is actually signed.
install-windows-msix: $(WINDOWS_APP_BUNDLE)
	@echo "Packaging + self-signing MSIX for local install..."
	@powershell -ExecutionPolicy Bypass -File windows_app/build_msix.ps1 -Arch $(ARCH) -Sign
	@echo "Installing MSIX package locally..."
	@powershell -ExecutionPolicy Bypass -File windows_app/build_msix.ps1 -Arch $(ARCH) -Install

# Removes the package (per-user) and the throwaway signing cert; untrusting the
# machine-store cert self-elevates via UAC.
uninstall-windows-msix:
	@echo "Removing installed MSIX package and throwaway cert..."
	@powershell -ExecutionPolicy Bypass -File windows_app/build_msix.ps1 -Uninstall

# --- release-windows-msix: submit the MSIX to the Microsoft Store -----------
# Packs first via the 'windows-msixbundle' target, not the file: signed and unsigned
# packs write the same path, and Partner Center takes only the UNSIGNED form,
# so repacking is what guarantees the upload holds no leftover self-signed
# .msix from 'install-windows-msix'. The msstore CLI then uploads the package,
# creates a new submission carrying the listing metadata of the previous one,
# and commits it -- certification proceeds exactly as for a browser submission.
#
# One-time setup, both outside this Makefile (doc/dev/packaging.md):
#   - the msstore CLI, configured once with the Partner Center API credentials
#     ('msstore reconfigure'; they persist in Windows Credential Manager)
#   - KEYHAC_STORE_PRODUCT_ID in windows_app/store.env: the listing's 9N...
#     Store product ID (see store.env.example)
#
# Poll certification afterwards with: msstore submission status <product id>
#
# msstore runs through `cmd //c`, not directly. msstore.exe is a WindowsApps
# app execution alias, and MSYS2's sh never sees such a child exit: msstore
# finishes (the submission goes on into certification) but the recipe waits
# forever, with no msstore process left to find. `cmd` reaps it and passes
# the exit code through. stdin is /dev/null because on a failure msstore asks
# "Press Enter to open the browser" and would wait on the terminal for good.
#
# Mirrors WINDOWS_ZIP: build_msix.ps1 derives its version from the same
# __version__ literal as KEYHAC_VERSION, plus the Store-required ".0" revision,
# so this is the path the pack above just wrote.
WINDOWS_MSIXBUNDLE := windows_app/build/Keyhac-$(KEYHAC_VERSION).0.msixbundle

release-windows-msix: windows-msixbundle
	@command -v msstore >/dev/null 2>&1 || { \
		echo "ERROR: msstore CLI not found on PATH."; \
		echo "       Install: winget install \"Microsoft Store Developer CLI\", then run 'msstore reconfigure'."; \
		exit 1; }
	@test -f windows_app/store.env || { \
		echo "ERROR: windows_app/store.env not found."; \
		echo "       Copy windows_app/store.env.example to store.env and fill it in."; \
		exit 1; }
	@. ./windows_app/store.env; \
	test -n "$$KEYHAC_STORE_PRODUCT_ID" || { \
		echo "ERROR: KEYHAC_STORE_PRODUCT_ID is not set in windows_app/store.env."; \
		echo "       Add the listing's 9N... product ID (see store.env.example)."; \
		exit 1; }; \
	test -f "$(WINDOWS_MSIXBUNDLE)" || { \
		echo "ERROR: $(WINDOWS_MSIXBUNDLE) missing after packing."; \
		exit 1; }; \
	echo "Submitting $(WINDOWS_MSIXBUNDLE) to the Microsoft Store ($$KEYHAC_STORE_PRODUCT_ID)..."; \
	cmd //c msstore publish "$(WINDOWS_MSIXBUNDLE)" -id "$$KEYHAC_STORE_PRODUCT_ID" </dev/null

# Everything the Windows build machinery generates. Plain rm rather than
# `build.ps1 -Clean` (identical effect) so this works on any OS and
# `make clean` does not fail on macOS.
clean-windows:
	@echo "Cleaning Windows build artifacts (bundle, zip, .msix, certs)..."
	@rm -rf windows_app/build
	@echo "Windows build artifacts removed"

# The CPython embeddable zips build.ps1 downloads on the first build, kept so
# later builds do not re-download ~10MB. Excluded from `clean` for that reason:
# cleaning a build should never cost you a download.
clean-windows-cache:
	@echo "Removing windows_app/.cache/ (downloaded CPython embeddable zips)..."
	@rm -rf windows_app/.cache
	@echo "Download cache removed; the next Windows build will re-download"
