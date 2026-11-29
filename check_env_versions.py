#!/usr/bin/env python3
"""
check_env_versions.py - Check Environments

Assesses the pinned package versions in conda environment YAML files
(conda: Anaconda.org, pip: PyPI, Python lifecycle: endoflife.date).

  CURRENT  latest release        REVIEW  update recommended
  STABLE   older, can stay       UPDATE  update required

Usage:  check_env_versions.py envs/*.yaml [-t] [-o] [--csv report.csv]
Exit:   0 ok | 1 UPDATE or NOT FOUND | 2 unreadable file
"""

import argparse
import csv
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

__version__ = "3.2.0"
TOOL_NAME = "Check Environments"

# --- Configuration ---------------------------------------------------------

ANACONDA_API = "https://api.anaconda.org/package/{channel}/{name}"
PYPI_API = "https://pypi.org/pypi/{name}/json"
EOL_API = "https://endoflife.date/api/{product}.json"

CHANNEL_ALIASES = {"defaults": "anaconda", "main": "anaconda"}
FALLBACK_CHANNELS = ["conda-forge", "bioconda"]

# conda name -> endoflife.date product
LIFECYCLE_PRODUCTS = {"python": "python", "nodejs": "nodejs"}

# Tools without further development
SUPERSEDED = {
    "blast-legacy": "superseded by 'blast' (BLAST+); legacy BLAST is no longer developed",
}

DEFAULT_REVIEW_AFTER = 2.0   # years
DEFAULT_UPDATE_AFTER = 5.0   # years

# Hidden with --tools-only
SYSTEM_PACKAGES = {
    "_libgcc_mutex", "_openmp_mutex", "_sysroot_linux-64", "blas", "bzip2",
    "c-ares", "ca-certificates", "certifi", "icu", "intel-openmp", "keyutils",
    "krb5", "ld_impl_linux-64", "libblas", "libcblas", "libcurl", "libedit",
    "libev", "libexpat", "libffi", "libgcc", "libgcc-ng", "libgfortran",
    "libgfortran-ng", "libgfortran4", "libgfortran5", "libgomp", "liblapack",
    "liblzma", "libmpdec", "libnghttp2", "libnsl", "libopenblas", "libsqlite",
    "libssh2", "libstdcxx", "libstdcxx-ng", "libuuid", "libxcrypt", "libzlib",
    "lz4-c", "mkl", "ncurses", "openssl", "pip", "readline", "setuptools",
    "sqlite", "tk", "tzdata", "wheel", "xz", "yaml", "zlib", "zstd",
    "perl-threaded",
}

ASSESSMENTS = ["CURRENT", "STABLE", "REVIEW", "UPDATE",
               "UNPINNED", "RANGE", "NOT FOUND", "ERROR"]

PRERELEASE_RE = re.compile(r"(a|b|rc|alpha|beta|dev|pre)\d*", re.I)
TODAY = dt.date.today()
TIMEOUT = 25

# --- Terminal output helpers -----------------------------------------------

USE_COLOR = sys.stdout.isatty()
COLORS = {"red": "31", "green": "32", "yellow": "33", "cyan": "36",
          "grey": "90", "bold": "1"}
ASSESSMENT_COLOR = {"CURRENT": "green", "STABLE": "green", "REVIEW": "yellow",
                    "UPDATE": "red", "UNPINNED": "grey", "RANGE": "grey",
                    "NOT FOUND": "yellow", "ERROR": "yellow"}
WIDTH = 92


def style(text, name):
    if not USE_COLOR or not name:
        return text
    return "\033[{}m{}\033[0m".format(COLORS[name], text)

# --- Versions --------------------------------------------------------------

try:
    from packaging.version import InvalidVersion, Version
except ImportError:
    Version = None


def _fallback_key(v):
    parts = []
    for token in re.split(r"[.\-_+]", str(v)):
        m = re.match(r"(\d*)(.*)", token)
        parts.append((int(m.group(1)) if m.group(1) else -1, m.group(2)))
    return tuple(parts)


def version_key(v):
    if Version is not None:
        try:
            return (1, Version(str(v)), ())
        except InvalidVersion:
            return (0, Version("0"), _fallback_key(v))
    return (1, 0, _fallback_key(v))


def compare(a, b):
    ka, kb = version_key(a), version_key(b)
    return (ka > kb) - (ka < kb)


def is_prerelease(v):
    return bool(PRERELEASE_RE.search(str(v).split("+")[0].split(".", 1)[-1]))


def numbers(v):
    return [int(x) for x in re.findall(r"\d+", str(v))]


def update_level(current, latest):
    a, b = numbers(current), numbers(latest)
    for i, label in enumerate(("major", "minor", "patch")):
        if (a[i] if i < len(a) else 0) != (b[i] if i < len(b) else 0):
            return label
    return "patch"


def resolve_pin(pinned, op, versions):
    """conda '=' is fuzzy (2.2 -> 2.2.x), '==' is exact."""
    if op == "==":
        return pinned if pinned in versions else None
    matches = [v for v in versions
               if v == pinned or v.startswith(pinned + ".")]
    stable = [v for v in matches if not is_prerelease(v)] or matches
    return max(stable, key=version_key) if stable else None


def years_since(date):
    return (TODAY - date).days / 365.25 if date else None


def fmt_age(years):
    return "{:.1f} years".format(years) if years is not None else "unknown age"

# --- YAML parsing ----------------------------------------------------------


def load_yaml(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    try:
        import yaml
        return yaml.safe_load(text) or {}
    except ImportError:
        return _mini_yaml(text)


def _mini_yaml(text):
    """Fallback parser if PyYAML is missing."""
    data = {"channels": [], "dependencies": []}
    section, pip_list = None, None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        stripped = line.strip()
        if indent == 0 and ":" in stripped and not stripped.startswith("-"):
            key, _, val = stripped.partition(":")
            section = key.strip()
            if val.strip():
                data[section] = val.strip().strip("'\"")
            pip_list = None
            continue
        if stripped.startswith("- "):
            item = stripped[2:].strip().strip("'\"")
            if section == "dependencies":
                if item == "pip:":
                    pip_list = []
                    data["dependencies"].append({"pip": pip_list})
                elif pip_list is not None and indent > 2:
                    pip_list.append(item)
                else:
                    pip_list = None
                    data["dependencies"].append(item)
            elif section == "channels":
                data["channels"].append(item)
    return data


CONDA_SPEC_RE = re.compile(
    r"^(?:(?P<channel>[^:\s]+)::)?(?P<name>[A-Za-z0-9_.\-]+)\s*"
    r"(?P<op>==|>=|<=|=|>|<|~=|!=)?\s*(?P<version>[^=\s,]*)?"
    r"(?:=(?P<build>\S+))?")
PIP_SPEC_RE = re.compile(
    r"^(?P<name>[A-Za-z0-9_.\-]+)(?:\[[^\]]*\])?\s*"
    r"(?P<op>===|==|>=|<=|~=|!=|>|<)?\s*(?P<version>[^;,\s]*)?")


def parse_dependencies(data):
    deps = []
    for dep in data.get("dependencies") or []:
        if isinstance(dep, dict):
            for pkg in dep.get("pip") or []:
                pkg = str(pkg).strip()
                if pkg.startswith(("-", "git+", "http", "file:")):
                    continue
                m = PIP_SPEC_RE.match(pkg)
                if m:
                    op = m.group("op") or ""
                    deps.append(dict(name=m.group("name"),
                                     version=m.group("version") or "",
                                     op="=" if op in ("==", "===") else op,
                                     source="pip", channel=None, build=""))
            continue
        m = CONDA_SPEC_RE.match(str(dep).strip())
        if not m:
            continue
        deps.append(dict(name=m.group("name"),
                         version=(m.group("version") or "").rstrip("*").rstrip("."),
                         op=m.group("op") or "", source="conda",
                         channel=m.group("channel"), build=m.group("build") or ""))
    return deps


def collect_files(paths):
    """Expand directories to *.yaml / *.yml files."""
    files = []
    for p in paths:
        if os.path.isdir(p):
            for root, dirs, names in os.walk(p):
                dirs.sort()
                files += [os.path.join(root, n) for n in sorted(names)
                          if n.endswith((".yaml", ".yml"))]
        else:
            files.append(p)
    return list(dict.fromkeys(files))

# --- Remote lookups --------------------------------------------------------

_cache = {}


def get_json(url):
    if url in _cache:
        return _cache[url]
    req = urllib.request.Request(
        url, headers={"User-Agent": "check_env_versions/" + __version__})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            result = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        result = None if err.code == 404 else {"_error": "HTTP {}".format(err.code)}
    except Exception as err:
        result = {"_error": str(err)}
    _cache[url] = result
    return result


def _date(value):
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def conda_releases(name, channels):
    error = None
    for ch in channels:
        data = get_json(ANACONDA_API.format(channel=ch, name=name))
        if data is None:
            continue
        if "_error" in data:
            error = data["_error"]
            continue
        dates = {}
        for f in data.get("files") or []:
            v, d = f.get("version"), _date(f.get("upload_time"))
            if v and (v not in dates or (d and (dates[v] is None or d < dates[v]))):
                dates[v] = d
        for v in data.get("versions") or []:
            dates.setdefault(v, None)
        if dates:
            return dates, ch, None
    return {}, None, error


def pypi_releases(name):
    data = get_json(PYPI_API.format(name=name))
    if data is None:
        return {}, None, None
    if "_error" in data:
        return {}, None, data["_error"]
    dates = {}
    for v, files in (data.get("releases") or {}).items():
        files = [f for f in files if not f.get("yanked")]
        if files:
            ds = [d for d in (_date(f.get("upload_time")) for f in files) if d]
            dates[v] = min(ds) if ds else None
    return dates, "pypi", None


def lifecycle(product):
    data = get_json(EOL_API.format(product=product))
    return data if isinstance(data, list) else None

# --- Assessment ------------------------------------------------------------


def _lifecycle_date(value):
    if isinstance(value, bool):
        return TODAY if value else None
    return _date(value)


def assess_runtime(product, pinned_release, latest, cycles):
    """Python / Node.js: official support dates."""
    cycle_id = ".".join(str(x) for x in numbers(pinned_release)[:2])
    if product == "nodejs":
        cycle_id = str(numbers(pinned_release)[0])
    cycle = next((c for c in cycles if str(c.get("cycle")) == cycle_id), None)
    if cycle is None:
        return None
    eol = _lifecycle_date(cycle.get("eol"))
    bugfix_end = _lifecycle_date(cycle.get("support"))
    name = "{} {}".format(product.capitalize(), cycle_id)

    if eol and eol <= TODAY:
        return "UPDATE", "{} reached end of life on {} (no security fixes)".format(name, eol)
    if eol and (eol - TODAY).days < 365:
        return "REVIEW", "{} reaches end of life on {}".format(name, eol)
    if bugfix_end and bugfix_end <= TODAY:
        state = "security fixes only until {}".format(eol) if eol else "security fixes only"
    else:
        state = "full support (bug and security fixes)"
        if bugfix_end:
            state += " until {}".format(bugfix_end)
    label = "CURRENT" if compare(pinned_release, latest) >= 0 else "STABLE"
    return label, "{}: {}".format(name, state)


def assess(dep, releases, cfg):
    stable = [v for v in releases if not is_prerelease(v)] or list(releases)
    latest = max(stable, key=version_key)
    latest_date = releases.get(latest)
    notes = []

    if not dep["version"]:
        return "UNPINNED", "", ["no version pinned; latest is {}".format(latest)]
    if dep["op"] in (">=", ">", "<", "<=", "!=", "~="):
        return "RANGE", "", ["version range {}{}; latest is {}".format(
            dep["op"], dep["version"], latest)]

    pinned = resolve_pin(dep["version"], dep["op"], releases)
    if pinned is None:
        return "NOT FOUND", "", ["version {} does not exist in the searched channels "
                                 "(environment cannot be built)".format(dep["version"])]

    pinned_date = releases.get(pinned)
    age = years_since(pinned_date)

    if dep["name"].lower() in SUPERSEDED:
        return "UPDATE", pinned, [SUPERSEDED[dep["name"].lower()]]

    product = LIFECYCLE_PRODUCTS.get(dep["name"].lower())
    if product:
        cycles = lifecycle(product)
        result = assess_runtime(product, pinned, latest, cycles) if cycles else None
        if result:
            label, note = result
            if label == "STABLE":
                note += "; latest is {}".format(latest)
            return label, pinned, [note]

    # other packages: release age + size of the version gap
    if compare(pinned, latest) >= 0:
        label = "CURRENT"
        latest_age = years_since(latest_date)
        if latest_age is not None and latest_age > cfg.update_after:
            notes.append("no new release for {} (project may be unmaintained)".format(
                fmt_age(latest_age)))
        return label, pinned, notes

    level = update_level(pinned, latest)
    gap = "{} update to {} ({})".format(level, latest, latest_date or "date unknown")
    notes.append("pinned release is {} old; {} available".format(fmt_age(age), gap))

    if age is not None and age > cfg.update_after:
        label = "UPDATE"
    elif level == "major" or (age is not None and age > cfg.review_after):
        label = "REVIEW"
        if level == "major":
            notes.append("new major version: check the changelog for breaking changes")
    else:
        label = "STABLE"
    return label, pinned, notes


def evaluate(dep, channels, cfg):
    if dep["source"] == "pip":
        releases, found_in, err = pypi_releases(dep["name"])
    else:
        chans = channels
        if dep["channel"]:  # e.g. bioconda::samtools
            first = CHANNEL_ALIASES.get(dep["channel"], dep["channel"])
            chans = [first] + [c for c in channels if c != first]
        releases, found_in, err = conda_releases(dep["name"], chans)

    base = dict(dep, latest="", latest_date="", pinned_release="",
                pinned_date="", found_in=found_in or "", error=err or "")
    if not releases:
        label = "ERROR" if err else "NOT FOUND"
        note = err if err else "package not found in any channel"
        return dict(base, assessment=label, notes=[note])

    stable = [v for v in releases if not is_prerelease(v)] or list(releases)
    latest = max(stable, key=version_key)
    label, pinned, notes = assess(dep, releases, cfg)
    return dict(base, latest=latest, latest_date=str(releases.get(latest) or ""),
                pinned_release=pinned,
                pinned_date=str(releases.get(pinned) or "") if pinned else "",
                assessment=label, notes=notes)


def file_warnings(data, deps):
    warnings = []
    chans = [str(c) for c in data.get("channels") or []]
    if "defaults" in chans:
        warnings.append("channel 'defaults' listed; Bioconda recommends "
                        "conda-forge + bioconda only (channel_priority: strict)")
    if "bioconda" in chans and "conda-forge" in chans \
            and chans.index("bioconda") < chans.index("conda-forge"):
        warnings.append("bioconda is listed before conda-forge; "
                        "recommended order is conda-forge, bioconda")
    if "bioconda" in chans and "conda-forge" not in chans:
        warnings.append("conda-forge missing; most Bioconda packages depend on it")
    if any(d["build"] for d in deps):
        warnings.append("build strings pinned (looks like 'conda env export'); "
                        "consider pinning name=version only")
    return warnings

# --- Output ----------------------------------------------------------------


def pinned_label(r):
    if not r["version"]:
        return "-"
    text = r["version"] if r["op"] in ("", "=", "==") else r["op"] + r["version"]
    if r["pinned_release"] and r["pinned_release"] != r["version"]:
        text += " (" + r["pinned_release"] + ")"
    return text


def print_header(n_files):
    line = "─" * WIDTH
    print(style(line, "grey"))
    print(style(" {}".format(TOOL_NAME), "bold") + style("  v{}".format(__version__), "grey"))
    print(style(" {} environment file(s) · {}".format(n_files, TODAY), "grey"))
    print(style(line, "grey"))


def print_file_report(path, data, results, warnings, cfg):
    print()
    print(style("▸ {}".format(path), "bold") + style("  (env: {})".format(
        data.get("name") or "-"), "grey"))
    for w in warnings:
        print(style("  ! " + w, "yellow"))

    shown = ("REVIEW", "UPDATE", "NOT FOUND", "ERROR")
    rows = [r for r in results if not cfg.only_issues or r["assessment"] in shown]
    if not rows:
        print("  no issues found" if cfg.only_issues else "  no packages found")
        return

    w = max(7, max(len(r["name"]) for r in rows))
    pw = max(6, max(len(pinned_label(r)) for r in rows))
    fmt = "  {:<{w}}  {:<{pw}}  {:<10}  {:<12}  {}"
    print(style(fmt.format("Package", "Pinned", "Released", "Latest", "Assessment",
                           w=w, pw=pw), "bold"))
    for r in rows:
        print(fmt.format(r["name"], pinned_label(r), r["pinned_date"] or "-",
                         r["latest"] or "-",
                         style(r["assessment"], ASSESSMENT_COLOR.get(r["assessment"])),
                         w=w, pw=pw))
        if not cfg.no_notes:
            for note in r["notes"]:
                print(style("  {:<{w}}  ↳ {}".format("", note, w=w), "grey"))


def print_summary(summary):
    print()
    print(style("Summary", "bold"))
    print(style("─" * WIDTH, "grey"))
    cols = [a for a in ASSESSMENTS if any(c.get(a) for c in summary.values())]
    w = max(4, max(len(p) for p in summary))
    print(style("  {:<{w}}".format("File", w=w)
                + "".join("{:>11}".format(c) for c in cols), "bold"))
    for path, counts in summary.items():
        print("  {:<{w}}".format(path, w=w)
              + "".join("{:>11}".format(counts.get(c, 0)) for c in cols))
    print()


FIELDS = ["file", "env", "name", "source", "op", "version", "pinned_release",
          "pinned_date", "latest", "latest_date", "found_in", "assessment", "notes"]


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            writer.writerow(dict(r, notes="; ".join(r["notes"])))




# --- Main ------------------------------------------------------------------


def build_parser():
    p = argparse.ArgumentParser(
        prog="check_env_versions.py",
        description="{}: assess pinned package versions in conda environment "
                    "YAML files.".format(TOOL_NAME),
        epilog="Assessments: CURRENT (latest), STABLE (older but fine), "
               "REVIEW (update recommended), UPDATE (update required), "
               "UNPINNED (no version), RANGE (e.g. >=1.0), NOT FOUND, ERROR. "
               "Exit status: 0 = ok, 1 = UPDATE or NOT FOUND (with --strict "
               "also REVIEW), 2 = unreadable file.")
    p.add_argument("paths", nargs="+", metavar="PATH",
                   help="environment file(s) or directories "
                        "(searched recursively for *.yaml / *.yml)")
    p.add_argument("-t", "--tools-only", action="store_true",
                   help="hide low-level packages (libgcc, zlib, openssl, ...)")
    p.add_argument("-o", "--only-issues", action="store_true",
                   help="list only REVIEW, UPDATE, NOT FOUND and ERROR")
    p.add_argument("-q", "--no-notes", action="store_true",
                   help="hide the explanation line below each package")
    p.add_argument("-c", "--channel", action="append", default=[], metavar="NAME",
                   help="additional channel to search (repeatable)")
    p.add_argument("--review-after", type=float, default=DEFAULT_REVIEW_AFTER,
                   metavar="YEARS",
                   help="flag pins older than this as REVIEW (default: %(default)s)")
    p.add_argument("--update-after", type=float, default=DEFAULT_UPDATE_AFTER,
                   metavar="YEARS",
                   help="flag pins older than this as UPDATE (default: %(default)s)")
    p.add_argument("--strict", action="store_true",
                   help="exit with status 1 for REVIEW as well")
    p.add_argument("--csv", metavar="FILE", help="write results as CSV")
    p.add_argument("-j", "--threads", type=int, default=8, metavar="N",
                   help="parallel lookups (default: %(default)s)")
    p.add_argument("--timeout", type=int, default=25, metavar="SEC",
                   help="timeout per request in seconds (default: %(default)s)")
    p.add_argument("--no-color", action="store_true", help="disable coloured output")
    p.add_argument("-V", "--version", action="version",
                   version="%(prog)s " + __version__)
    return p


def main(argv=None):
    global USE_COLOR, TIMEOUT
    cfg = build_parser().parse_args(argv)
    if cfg.no_color:
        USE_COLOR = False
    TIMEOUT = cfg.timeout

    files = collect_files(cfg.paths)
    if not files:
        print("error: no environment files found", file=sys.stderr)
        return 2

    print_header(len(files))
    per_file, all_rows, summary = [], [], {}
    unreadable = False

    with ThreadPoolExecutor(max_workers=max(1, cfg.threads)) as pool:
        for path in files:
            try:
                data = load_yaml(path)
                if not isinstance(data, dict) or "dependencies" not in data:
                    raise ValueError("no 'dependencies' section")
            except Exception as err:
                msg = str(err).strip()
                reason = msg.splitlines()[0] if msg else type(err).__name__
                print(style("\n✗ {}: cannot read file ({})".format(path, reason), "red"))
                unreadable = True
                continue

            deps = parse_dependencies(data)
            warnings = file_warnings(data, deps)
            if cfg.tools_only:
                deps = [d for d in deps if d["name"].lower() not in SYSTEM_PACKAGES]
            channels = list(dict.fromkeys(
                CHANNEL_ALIASES.get(str(c), str(c))
                for c in list(data.get("channels") or []) + cfg.channel + FALLBACK_CHANNELS
                if str(c) != "nodefaults"))
            results = list(pool.map(lambda d: evaluate(d, channels, cfg), deps))

            print_file_report(path, data, results, warnings, cfg)

            per_file.append((path, data, results, warnings))
            counts = {}
            for r in results:
                counts[r["assessment"]] = counts.get(r["assessment"], 0) + 1
                all_rows.append(dict(r, file=path, env=data.get("name") or ""))
            summary[path] = counts

    if summary:
        print_summary(summary)
    if cfg.csv:
        write_csv(cfg.csv, all_rows)
        print("CSV written to {}".format(cfg.csv))

    if unreadable:
        return 2
    failing = ("UPDATE", "NOT FOUND") + (("REVIEW",) if cfg.strict else ())
    return 1 if any(c.get(a) for c in summary.values() for a in failing) else 0


if __name__ == "__main__":
    sys.exit(main())
