#!/usr/bin/env python3
"""Show which slicer (or other program) last saved a .3mf file.

Usage:
  identify_3mf.py FILE_OR_DIR...            one line per file (dirs are searched recursively)
  identify_3mf.py -v FILE                   also show the evidence
  identify_3mf.py --summary DIR             count files per program
  identify_3mf.py --json FILE_OR_DIR...     machine-readable output

Only the Python standard library is needed.
"""
import argparse
import html
import json
import os
import re
import sys
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

HEAD = 256 * 1024          # metadata is at the start of the model file
MAX_CONFIG = 16 * 1024 * 1024

# Application name as written in the file (lower case) -> name to show
NAMES = {
    "bambustudio": "Bambu Studio",
    "orcaslicer": "OrcaSlicer",
    "snapmaker_orca": "Snapmaker Orca",
    "qidislicer": "QIDISlicer",
    "qidistudio": "QIDI Studio",
    "elegooslicer": "ElegooSlicer",
    "creality_print": "Creality Print",
    "anycubicslicernext": "Anycubic Slicer Next",
}

# <header_item key="X-???-Client-Version"> in Metadata/slice_info.config
CLIENT_PREFIXES = {
    "BBL": "Bambu Studio or a program derived from it",
    "SM": "Snapmaker Orca",
    "QDT": "QIDI Studio",
    "CX": "Creality Print",
}

# OrcaSlicer up to 2.3.x and Snapmaker Orca up to 2.3.x both claim to be
# "BambuStudio-<their own version>". Real Bambu Studio versions look like
# 02.06.00.51; the Orca ones look like 2.3.1. These settings exist in
# Snapmaker Orca but not in OrcaSlicer (compared in both source trees).
SNAPMAKER_KEYS = {
    "tool_change_temprature_wait",      # sic
    "ramming_pressure_advance_value",
    "ramming_line_width_ratio",
}


def read(z, name, limit=MAX_CONFIG):
    """Text of a zip entry (at most `limit` bytes), or '' if it is missing."""
    try:
        with z.open(name) as f:
            data = f.read(limit)
    except KeyError:
        return ""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    return data.decode("utf-8-sig", "replace")


def attributes(tag):
    return {k: html.unescape(a or b) for k, a, b in
            re.findall(r"""([\w:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""", tag)}


def model_path(z):
    for tag in re.findall(r"<Relationship\s[^>]*>", read(z, "_rels/.rels", HEAD)):
        a = attributes(tag)
        if a.get("Type", "").endswith("/3dmodel"):
            return a.get("Target", "").lstrip("/")
    return "3D/3dmodel.model"


def split_version(text):
    """'PrusaSlicer-2.4.0+win64' -> ('PrusaSlicer', '2.4.0+win64')"""
    m = re.match(r"(.+?)[-\s]+[Vv]?(\d+(?:\.\d+)+\S*)", text)
    return (m[1], m[2]) if m else (text, "")


def result(program, version="", evidence=(), note=""):
    return {"program": program, "version": version, "note": note, "evidence": list(evidence)}


def disguised_orca(z, version, evidence):
    """Tell apart the Orca variants that call themselves BambuStudio."""
    try:
        settings = json.loads(read(z, "Metadata/project_settings.config"))
    except ValueError:
        settings = None
    if not isinstance(settings, dict) or not settings:
        return result("OrcaSlicer or Snapmaker Orca", version, evidence,
                      "claims to be Bambu Studio; no settings that tell the two apart")
    found = sorted(SNAPMAKER_KEYS & settings.keys())
    if found:
        evidence.append("Snapmaker-only settings: " + ", ".join(found))
        return result("Snapmaker Orca", version, evidence, "claims to be Bambu Studio")
    evidence.append("version is in OrcaSlicer style, and no Snapmaker-only settings")
    return result("OrcaSlicer", version, evidence, "claims to be Bambu Studio")


MS_ROOT = ('<model unit="millimeter" xml:lang="en-US" '
           'xmlns:m="http://schemas.microsoft.com/3dmanufacturing/material/2015/02" '
           'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">')


def guess_exporter(z, head):
    """Guess the CAD program from the file's style, when it names no program.

    These are inferences from sample files, not documented signatures.
    """
    root = re.search(r"<model\s[^>]*>", head)
    root = root[0] if root else ""
    lib3mf = "3dmanufacturing/securecontent/2019/04" in root   # lib3mf 2.x lists all namespaces
    bodies = re.findall(r'<object\s[^>]*?name="((?:Body|K\u00f6rper)\d+)"', head)

    if "PTC_onshape_metadata" in head:       # Onshape states it itself
        return result("Onshape", "", ["metadata PTC_onshape_metadata"],
                      "CAD export, not a slicer")

    title = re.search(r'<metadata name="Title" type="QName" preserve="1">([^<]*)<', head)
    if lib3mf and title and "<m:colorgroup" in head:
        evidence = [f"lib3mf file with Fusion-style title: {html.unescape(title[1])}",
                    "colours stored as m:colorgroup"]
        if bodies:
            evidence.append(f"Fusion default body name: {bodies[0]}")
        return result("Autodesk Fusion (probably)", "", evidence, "CAD export, not a slicer")
    if lib3mf and bodies and attributes(root).get("unit") == "centimeter":
        return result("Autodesk Fusion (probably)", "",
                      [f"default body name {bodies[0]}, and centimeters (Fusion's internal unit)"],
                      "CAD export, not a slicer")
    # Same root element and same unusual relationship layout as the sample
    # models that come with 3D Builder
    if (root == MS_ROOT and re.search(
            r'<Relationship Target="/3D/3dmodel\.model" Id="rel-?\d+" Type="[^"]*/3dmodel" />',
            read(z, "_rels/.rels", HEAD))):
        return result("Microsoft 3D Builder (probably)", "",
                      ["XML layout identical to 3D Builder's own sample models"],
                      "or another Windows 3D app; not a slicer")
    if "schemas.autodesk.com/dmg/" in root:
        return result("Autodesk program (probably)", "", ["Autodesk XML namespaces"],
                      "exact program not stated")
    # Shapr3D: bare lib3mf file with named objects, where spaces in the names
    # have become underscores. Its default body names are "Body 01", "Body 02"...
    names = [html.unescape(n) for n in re.findall(r'<object\s[^>]*?name="([^"]*)"', head)]
    default = [n for n in names if re.match(r"Body_\d\d", n)]
    bare = "<metadata" not in head and "<m:colorgroup" not in head
    if lib3mf and names and not any(" " in n for n in names) and (default or bare):
        evidence = [f"lib3mf file with names in Shapr3D style: {(default or names)[0]}"]
        if bare:
            evidence.append("no title, metadata or colours, like known Shapr3D exports")
        return result("Shapr3D (probably)", "", evidence, "CAD export, not a slicer")
    if lib3mf:
        return result("Unknown", "", ["namespace list typical of lib3mf 2.x"],
                      "written with the lib3mf library, which many CAD programs use")
    return None


def identify_zip(z):
    names = z.namelist()
    path = model_path(z)
    if path not in names:
        path = next((n for n in names if n.lower().endswith(".model")), path)
    head = read(z, path, HEAD)

    meta = {}
    for tag, value in re.findall(r"<metadata\s([^>]*[^/])>([^<]*)<", head):
        meta.setdefault(attributes(tag).get("name", ""), html.unescape(value).strip())
    app = meta.get("Application", "")
    evidence = [f"{path}: Application = {app}"] if app else []

    # Cura rarely writes Application, but project files have their own folder
    if "Cura/version.ini" in names:
        m = re.search(r"cura_version\s*=\s*(\S+)", read(z, "Cura/version.ini", HEAD))
        version = m[1] if m else ""
        evidence.append(f"Cura/version.ini: cura_version = {version}")
        return result("Cura", version, evidence)

    client = {}
    for tag in re.findall(r"<header_item\s[^>]*>", read(z, "Metadata/slice_info.config", HEAD)):
        a = attributes(tag)
        client[a.get("key", "")] = a.get("value", "")

    # Newer OrcaSlicer: claims a real Bambu version, but adds its own header
    if "OrcaSlicer-Version" in client and (not app or app.startswith("BambuStudio")):
        version = client["OrcaSlicer-Version"]
        evidence.append(f"Metadata/slice_info.config: OrcaSlicer-Version = {version}")
        return result("OrcaSlicer", version, evidence,
                      "claims to be Bambu Studio" if app else "")

    if app:
        name, version = split_version(app)
        if name == "BambuStudio" and version and not re.match(r"\d\d\.\d\d\.", version):
            return disguised_orca(z, version, evidence)
        if name == meta.get("ApplicationName"):      # SuperSlicer: fuller version here
            version = meta.get("ApplicationVersion") or version
        return result(NAMES.get(name.lower(), name), version, evidence)

    # Slic3r family: the settings file starts with "; generated by X 1.2.3 on ..."
    for n in names:
        if re.fullmatch(r"Metadata/(Slic3r|SuperSlicer)\w*\.config", n):
            m = re.search(r"^; generated by (.+?) on \d{4}-", read(z, n, 4096), re.M)
            if m:
                name, version = split_version(m[1])
                evidence.append(f"{n}: {m[0].lstrip('; ')}…")
                return result(NAMES.get(name.lower(), name), version, evidence)

    for key, version in client.items():
        m = re.fullmatch(r"X-(\w+)-Client-Version", key)
        if m and m[1] in CLIENT_PREFIXES:
            evidence.append(f"Metadata/slice_info.config: {key} = {version}")
            return result(CLIENT_PREFIXES[m[1]], version, evidence)

    if "schemas.slic3r.org/3mf" in head:
        return result("PrusaSlicer family", "", ["Slic3r XML namespace"], "exact program not stated")
    if "software.ultimaker.com/xml/cura" in head:
        return result("Cura", "", ["Cura XML namespace"], "model export, no version stored")

    if not head:
        return result("Unknown", "", [], "no 3D model inside; not a valid 3mf")
    guess = guess_exporter(z, head)
    if guess:
        return guess
    return result("Unknown", "", [], "no slicer traces; probably exported from a CAD/modelling program")


def identify(path):
    try:
        with zipfile.ZipFile(path) as z:
            r = identify_zip(z)
    except zipfile.BadZipFile:
        with open(path, "rb") as f:
            start = f.read(512)
        if not start:
            why = "empty file"
        elif re.match(rb"\s*(;|[GM]\d)", start):
            why = "this is G-code, not a 3mf"
        else:
            why = "not a 3mf (not a zip archive), or damaged"
        r = result("Error", note=why)
    except Exception as e:  # damaged or encrypted archives: report and carry on
        r = result("Error", note=f"{type(e).__name__}: {e}")
    return {"file": path, **r}


def find_files(paths):
    for p in paths:
        if os.path.isdir(p):
            for folder, dirs, files in os.walk(p):
                dirs.sort()
                for f in sorted(files):
                    if f.lower().endswith(".3mf"):
                        yield os.path.join(folder, f)
        else:
            yield p


def label(r):
    return f"{r['program']} {r['version']}".strip()


def main():
    ap = argparse.ArgumentParser(description="Show which slicer last saved a 3mf file.")
    ap.add_argument("paths", nargs="+", metavar="FILE_OR_DIR")
    ap.add_argument("-v", "--verbose", action="store_true", help="show the evidence")
    out = ap.add_mutually_exclusive_group()
    out.add_argument("--summary", action="store_true", help="only count files per program")
    out.add_argument("--json", action="store_true", help="JSON output")
    args = ap.parse_args()
    sys.stdout.reconfigure(errors="surrogateescape")

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(identify, find_files(args.paths)))
    if not results:
        print("No .3mf files found.", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(results, indent=2))
    elif args.summary:
        for program, n in Counter(r["program"] for r in results).most_common():
            print(f"{n:6}  {program}")
    else:
        for r in results:
            note = f"  ({r['note']})" if r["note"] else ""
            print(f"{r['file']}: {label(r)}{note}")
            if args.verbose:
                for e in r["evidence"]:
                    print(f"    {e}")
    return 1 if any(r["program"] == "Error" for r in results) else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
        sys.exit(1)
