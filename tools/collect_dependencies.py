#!/usr/bin/env python3
"""
Keyhac Dependency Collection Script (shared, platform-agnostic)

Collects the *runtime* Python dependencies of Keyhac into a bundle's packages
directory. Shared by both bundle builds — ``macos_app/build.sh`` (into
``Resources/python_packages``) and ``windows_app/build.ps1`` (into
``Lib\\site-packages``); it makes no OS assumptions.

Rather than copying the entire virtual environment (which drags in test/build
tooling such as pytest), this resolves the dependency closure of the project's
declared dependencies — ``[project] dependencies`` in pyproject.toml — using
the installed package metadata and copies only those distributions.
Environment markers are honoured, so platform-specific requirements
(``pyobjc-framework-Cocoa; sys_platform == "darwin"``) are included/excluded
correctly for the build machine.

Each distribution is copied file-for-file from its ``RECORD`` (via
``importlib.metadata``), so its ``.dist-info`` — including the bundled license
text — travels with it. That ``.dist-info`` set is what
``tools/generate_third_party_notices.py`` later reads to build the bundle's
THIRD_PARTY_NOTICES file, so trimming to the real runtime set here also trims
the notices to what is actually shipped.

Note: PuiKit and desktop-io are installed editable during development and are
copied into the bundle separately by each build script (their editable shims
would be broken on the target machine), so they are intentionally not
collected here. Pass
``--include-deps-of puikit`` to still pull in PuiKit's own runtime deps (e.g.
``numpy``, which the Windows Direct2D backend imports) without copying PuiKit.

``--target-platform`` is for a bundle of another architecture than the venv's
(``win_arm64`` from an x64 venv): the venv still decides what is shipped and at
which versions, and those versions' wheels for the target are installed in
place of the venv's files, for the venv's Python version and ABI (``cp315t``
from a free-threaded venv). A version with no wheel for the target fails the
build.

The bundle ships what the venv holds, so two checks stop the collection
before anything is copied, PuiKit included:

- **Not from a package index.** A distribution installed editable, from a
  local directory, a local wheel or a VCS URL (it has a PEP 610
  ``direct_url.json``) may be a build no one released: a ``../puikit``
  checkout with uncommitted edits or past its last release. For a
  development build, ``KEYHAC_BUNDLE_ALLOW_LOCAL`` names the ones to let
  through (comma-separated, e.g. ``puikit``). That lets an editable PuiKit
  through, as the build scripts copy PuiKit from its source, but no other
  editable install, whose package would not be copied at all.
- **Outside a requirement.** Every pyproject requirement, and every
  requirement a collected distribution declares, must be satisfied by what is
  installed. An allowed editable PuiKit is the exception: its metadata keeps
  the version current when ``pip install -e`` ran, so it says nothing.
"""

import argparse
import importlib.metadata as importlib_metadata
import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import tomllib
from importlib.metadata import PackageNotFoundError
from pathlib import Path


def log_info(message):
    print(f"[INFO] {message}")


def log_error(message):
    print(f"[ERROR] {message}", file=sys.stderr)


def log_success(message):
    print(f"[SUCCESS] {message}")


def log_warning(message):
    print(f"[WARNING] {message}")


# Build/packaging tooling that must never be shipped even if it somehow appears
# in a dependency closure.
_SKIP_DISTRIBUTIONS = {
    "pip", "setuptools", "wheel", "distribute", "pkg-resources",
}

# Test suites a *runtime* distribution owns, and so cannot be dropped at the
# distribution level. PyObjCTest is pyobjc-core's own test suite: 560 of that
# distribution's files, and in the macOS bundle 16 MB, 140 .so files and their
# 140 .dSYM bundles - more than half of every per-binary codesign call, spent
# on code the app never imports.
_SKIP_TOP_LEVEL = {
    "PyObjCTest",
}


def _canonical(name):
    """PEP 503 canonical distribution name (for de-duplication/lookup)."""
    return re.sub(r"[-_.]+", "-", name).strip().lower()


def _parse_requirement(req_str):
    """
    Parse a requirement string into (canonical_name, marker).

    Uses ``packaging`` when available (present in the build venv) for correct
    marker/extra handling, and falls back to a minimal parser otherwise.
    ``marker`` is a packaging Marker or None.
    """
    try:
        from packaging.requirements import Requirement
        req = Requirement(req_str)
        return _canonical(req.name), req.marker
    except ImportError:
        # Minimal fallback: "<name>[extras] <specifiers> ; <marker>".
        spec, _, _marker = req_str.partition(";")
        name = re.split(r"[<>=!~;\[\( ]", spec.strip(), maxsplit=1)[0]
        return _canonical(name), None
    except Exception:
        # Unparseable requirement — treat as a bare name, no marker.
        name = re.split(r"[<>=!~;\[\( ]", req_str.strip(), maxsplit=1)[0]
        return _canonical(name), None


def _marker_satisfied(marker):
    """Evaluate an environment marker for the current build machine."""
    if marker is None:
        return True
    try:
        # Evaluated with no active extra, i.e. base install only.
        return bool(marker.evaluate())
    except Exception as exc:
        log_warning(f"Could not evaluate marker '{marker}' ({exc}); including dependency")
        return True


def read_seed_requirements(pyproject_file):
    """Read pyproject.toml, returning the marker-satisfied [project] dependencies."""
    seeds = []
    if not os.path.exists(pyproject_file):
        log_error(f"pyproject.toml not found: {pyproject_file}")
        return seeds

    log_info(f"Reading dependencies from: {pyproject_file}")
    with open(pyproject_file, "rb") as handle:
        pyproject = tomllib.load(handle)

    for req_str in pyproject.get("project", {}).get("dependencies", []):
        name, marker = _parse_requirement(req_str)
        if not name:
            continue
        if not _marker_satisfied(marker):
            log_info(f"Skipping (marker not satisfied for this platform): {req_str}")
            continue
        seeds.append(name)

    log_info(f"Found {len(seeds)} applicable top-level requirement(s)")
    return seeds


def resolve_runtime_closure(seed_names):
    """
    Resolve the full runtime dependency closure for *seed_names*.

    Returns a dict of canonical-name -> importlib.metadata.Distribution.
    """
    resolved = {}
    queue = list(seed_names)

    while queue:
        cname = _canonical(queue.pop(0))
        if cname in resolved or cname in _SKIP_DISTRIBUTIONS:
            continue

        try:
            dist = importlib_metadata.distribution(cname)
        except PackageNotFoundError:
            log_warning(f"Required distribution not installed, skipping: {cname}")
            continue

        resolved[cname] = dist

        for req_str in (dist.requires or []):
            dep_name, marker = _parse_requirement(req_str)
            if not dep_name or not _marker_satisfied(marker):
                continue  # extras and off-platform deps are gated out here
            if _canonical(dep_name) not in resolved:
                queue.append(dep_name)

    return resolved


#: Distributions the build scripts copy from their source rather than through
#: this collector, so an editable install of one still ships whole.
_COPIED_FROM_SOURCE = {"puikit", "desktop-io"}


def _local_source(dist):
    """Where *dist* was installed from when that was not a package index - an
    editable checkout, a local directory or wheel, a VCS URL, per its PEP 610
    ``direct_url.json`` - else None."""
    try:
        raw = dist.read_text("direct_url.json")
        info = json.loads(raw) if raw else None
    except Exception:
        return None
    if not info:
        return None
    url = info.get("url", "?")
    if (info.get("dir_info") or {}).get("editable"):
        return f"editable from {url}"
    if "vcs_info" in info:
        return f"{info['vcs_info'].get('vcs', 'VCS')} {url}"
    return url


def _allowed_local():
    """Canonical names ``KEYHAC_BUNDLE_ALLOW_LOCAL`` lets through though they
    were not installed from a package index."""
    raw = os.environ.get("KEYHAC_BUNDLE_ALLOW_LOCAL", "")
    return {_canonical(n) for n in raw.split(",") if n.strip()}


def verify_sources(resolved):
    """
    Check that every distribution came from a package index.

    Returns ``(ok, unversioned)``: *unversioned* is the set of canonical names
    whose installed version cannot be trusted (an allowed editable PuiKit),
    for ``verify_versions`` to skip.
    """
    allowed = _allowed_local()
    refused = {}
    unversioned = set()
    for cname in sorted(resolved):
        src = _local_source(resolved[cname])
        if not src:
            continue
        name = resolved[cname].metadata["Name"]
        editable = src.startswith("editable ")
        if editable and cname not in _COPIED_FROM_SOURCE:
            # Its RECORD names only the .dist-info and the shim: the package
            # itself would be missing from the bundle, allowed or not.
            refused[cname] = f"{src} (an editable install cannot be bundled)"
        elif cname in allowed:
            log_warning(f"{name} is not from a package index ({src}); bundled anyway, "
                        f"as KEYHAC_BUNDLE_ALLOW_LOCAL names it")
            if editable:
                unversioned.add(cname)
        else:
            refused[cname] = src

    if refused:
        log_error("Not installed from a package index, so the bundle could ship a "
                  "build no one released:")
        for cname, src in refused.items():
            log_error(f"  {resolved[cname].metadata['Name']}: {src}")
        log_error("Install the released versions first (for PuiKit: make install-puikit "
                  "PUIKIT_DIR=), or, for a development build only, name them in "
                  f"KEYHAC_BUNDLE_ALLOW_LOCAL={','.join(refused)}")
        return False, unversioned
    return True, unversioned


def verify_versions(pyproject_file, resolved, skip=()):
    """
    Check that what the venv has installed satisfies what is declared.

    The bundle ships whatever the build venv holds, so a venv that predates a
    raised pin (``puikit>=`` bumped, venv never refreshed) builds a bundle with
    the old version and nothing else notices: 2.7.0's first Windows zip shipped
    puikit 1.15.1 against a ``puikit>=1.15.2`` pin. Every ``[project]``
    requirement must be installed at a matching version, and so must each
    requirement a collected distribution declares. Distributions in *skip* are
    not checked. Returns True when all are.
    """
    try:
        from packaging.requirements import Requirement
    except ImportError:
        log_error("'packaging' is not installed in the build venv, so dependency "
                  "versions cannot be verified. Run: make install")
        return False

    with open(pyproject_file, "rb") as handle:
        declared = tomllib.load(handle).get("project", {}).get("dependencies", [])

    checks = [("pyproject.toml", req_str, True) for req_str in declared]
    for dist in resolved.values():
        for req_str in (dist.requires or []):
            checks.append((dist.metadata["Name"], req_str, False))

    problems = []
    for origin, req_str, required in checks:
        try:
            req = Requirement(req_str)
            # An extra is never active here; a marker that cannot be evaluated
            # gates the requirement out rather than failing the build on it.
            if req.marker is not None and not req.marker.evaluate({"extra": ""}):
                continue
        except Exception:
            continue
        if _canonical(req.name) in skip:
            continue
        dist = resolved.get(_canonical(req.name))
        if dist is None:
            if required:
                problems.append(f"{req.name} is not installed ({origin} requires {req_str})")
            continue
        if not req.specifier.contains(dist.version, prereleases=True):
            problems.append(f"{dist.metadata['Name']} {dist.version} is installed, "
                            f"but {origin} requires {req_str}")

    if problems:
        for problem in problems:
            log_error(problem)
        log_error("The build venv is out of date with pyproject.toml. Update it "
                  "(make install-puikit && make install), then rebuild.")
        return False
    log_success("Installed versions satisfy every declared requirement")
    return True


def _should_skip_file(rel_path):
    """
    Skip files that must not be copied into the bundle:
      - anything outside site-packages (scripts under ../../bin, etc.);
      - editable-install shims (a .pth or __editable__ finder points at the
        developer checkout and is meaningless on the target machine);
      - the _SKIP_TOP_LEVEL test packages that ride along inside a runtime
        distribution.
    """
    parts = rel_path.parts
    if not parts or parts[0] == ".." or parts[0].startswith(".."):
        return True
    first = parts[0]
    if first.endswith(".pth") or first.startswith("__editable__"):
        return True
    if first in _SKIP_TOP_LEVEL:
        return True
    return False


def copy_distribution(dist, dest_dir):
    """
    Copy every file a distribution owns (per its RECORD) into *dest_dir*,
    preserving the layout relative to site-packages. Returns the number of
    files copied.
    """
    files = dist.files or []
    copied = 0
    fallback_used = False

    for entry in files:
        rel_path = Path(str(entry))
        if _should_skip_file(rel_path):
            continue
        src = Path(dist.locate_file(entry))
        if not src.exists():
            continue
        dest = dest_dir / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        copied += 1

    if copied == 0:
        # No usable RECORD (e.g. odd install). Fall back to copying the
        # top-level import packages the distribution declares.
        fallback_used = True
        site_packages = Path(dist.locate_file(""))
        try:
            tops = dist.read_text("top_level.txt")
        except Exception:
            tops = None
        for top in (tops or "").splitlines():
            top = top.strip()
            if not top:
                continue
            for candidate in (site_packages / top, site_packages / f"{top}.py"):
                if candidate.is_dir():
                    dest = dest_dir / candidate.name
                    if dest.exists():
                        shutil.rmtree(dest)
                    shutil.copytree(candidate, dest)
                    copied += 1
                elif candidate.is_file():
                    shutil.copy2(candidate, dest_dir / candidate.name)
                    copied += 1

    if fallback_used and copied:
        log_warning(f"  {dist.metadata['Name']}: RECORD unavailable, copied by top_level.txt")

    return copied


def install_for_platform(dists, dest_dir, target_platform):
    """
    Install *dists*' exact versions into *dest_dir* from wheels for
    *target_platform*, for this interpreter's version and ABI. --no-deps
    because the closure is already resolved. Returns True on success.
    """
    major, minor = sys.version_info[:2]
    # A free-threaded interpreter loads only cp3XXt extension modules; pip's
    # default ABI for --python-version is the GIL build's cp3XX. "none" keeps
    # the version-specific pure wheels; py3-none-any needs no --abi at all.
    abi = f"cp{major}{minor}" + ("t" if sysconfig.get_config_var("Py_GIL_DISABLED") else "")
    command = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
               "--no-deps", "--only-binary=:all:", "--implementation", "cp",
               "--python-version", f"{major}.{minor}", "--abi", abi, "--abi", "none",
               "--platform", target_platform, "--target", str(dest_dir)]
    command += [f"{dist.metadata['Name']}=={dist.version}" for dist in dists]
    log_info(f"Installing {len(dists)} distribution(s) for {target_platform} ({abi})")
    if subprocess.run(command).returncode != 0:
        log_error(f"pip could not install every distribution for {target_platform} ({abi})")
        return False
    # Console scripts: the build venv's are outside site-packages, so
    # copy_distribution leaves them behind, and these go the same way.
    for scripts in ("bin", "Scripts"):
        shutil.rmtree(Path(dest_dir) / scripts, ignore_errors=True)
    return True


def verify_pyobjc(dest_dir):
    """Light sanity check that the PyObjC runtime landed (macOS platform layer)."""
    if sys.platform != "darwin":
        return True
    dest_dir = Path(dest_dir)
    required = ["objc", "Cocoa", "Quartz"]
    missing = [m for m in required if not (dest_dir / m).exists()]
    if missing:
        log_error(f"PyObjC runtime incomplete, missing: {', '.join(missing)}")
        log_error("Ensure the pyobjc frameworks are installed in the venv: make install")
        return False
    log_success("PyObjC runtime present")
    return True


def collect_dependencies(pyproject_file, dest_dir, include_deps_of=None,
                         target_platform=None):
    """
    Resolve and copy the runtime dependency closure. Returns True on success.

    *include_deps_of* is a list of distribution names that are bundled by some
    other means (e.g. PuiKit, whose source the build scripts copy in
    separately) but whose declared runtime dependencies must still be
    collected. Their dependency closure is included, but the named
    distributions themselves are not copied. This is how the Windows bundle
    picks up PuiKit's ``numpy`` dependency (the win32 backend imports numpy;
    the macOS backend does not).

    With *target_platform*, the closure's versions are installed from wheels
    for that platform rather than copied from the venv.
    """
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    deps_only = {_canonical(n) for n in (include_deps_of or [])}

    seeds = read_seed_requirements(pyproject_file)
    if not seeds and not deps_only:
        log_error("No applicable requirements found; nothing to collect")
        return False

    if deps_only:
        log_info(f"Also including runtime deps of: {', '.join(sorted(deps_only))} "
                 f"(these distributions are copied in separately, not here)")

    log_info("Resolving runtime dependency closure...")
    resolved = resolve_runtime_closure(seeds + sorted(deps_only))
    log_info(f"Runtime closure: {len(resolved)} distribution(s)")

    sources_ok, unversioned = verify_sources(resolved)
    if not sources_ok:
        return False
    if not verify_versions(pyproject_file, resolved, skip=unversioned):
        return False

    if target_platform:
        wanted = [dist for cname, dist in sorted(resolved.items()) if cname not in deps_only]
        if not install_for_platform(wanted, dest_dir, target_platform):
            return False
        log_success(f"Collected {len(wanted)} distributions for {target_platform}")
        return True

    total_files = 0
    failed = []
    for cname in sorted(resolved):
        if cname in deps_only:
            # Provided by another build step (e.g. PuiKit source); take its deps
            # from the closure but do not copy the distribution itself.
            log_info(f"Skipping copy of {cname} (bundled separately; deps kept)")
            continue
        dist = resolved[cname]
        name = dist.metadata["Name"]
        version = dist.version
        copied = copy_distribution(dist, dest_dir)
        if copied:
            log_info(f"Collected {name} {version} ({copied} files)")
            total_files += copied
        else:
            log_warning(f"No files copied for {name} {version}")
            failed.append(name)

    copied_dists = len(resolved) - sum(1 for c in resolved if c in deps_only)
    log_success(f"Collected {copied_dists} distributions, {total_files} files "
                f"(skipped test/build tooling)")

    if not verify_pyobjc(dest_dir):
        return False

    if failed:
        log_warning(f"Distributions with no files copied: {', '.join(failed)}")

    return True


def main():
    parser = argparse.ArgumentParser(
        description="Collect Keyhac runtime Python dependencies for the app bundle"
    )
    parser.add_argument("--pyproject", default="pyproject.toml",
                        help="Path to pyproject.toml (seeds come from [project] dependencies)")
    parser.add_argument("--dest", required=True,
                        help="Destination directory for packages")
    parser.add_argument("--include-deps-of", action="append", default=[], metavar="NAME",
                        help="Collect the runtime deps of NAME (a package bundled "
                             "separately, e.g. puikit) without copying NAME itself. "
                             "Repeatable.")
    parser.add_argument("--target-platform", metavar="TAG",
                        help="Install the closure's versions from wheels for this "
                             "platform tag (e.g. win_arm64) instead of copying the "
                             "venv's files: a bundle of another architecture.")
    args = parser.parse_args()

    pyproject_file = os.path.abspath(args.pyproject)
    dest_dir = os.path.abspath(args.dest)

    log_info("Keyhac Dependency Collection Script")
    log_info(f"pyproject: {pyproject_file}")
    log_info(f"Destination directory: {dest_dir}")

    if collect_dependencies(pyproject_file, dest_dir, include_deps_of=args.include_deps_of,
                            target_platform=args.target_platform):
        sys.exit(0)
    else:
        sys.exit(1)


if __name__ == "__main__":
    main()
