#!/usr/bin/env python3
"""Resolve the data folder (config/, state/, applications/); --init creates it."""
import argparse, json, os, shutil, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent   # plugin install dir, or the clone
ENV = "JOBHUNT_DATA_DIR"
DEFAULT_NAME = "job-hunt"
TRACKERS = {
    "tracker.md": "# Applications (submitted)\n\n"
                  "| Company | Role | Location | Applied | Status | Link | Notes |\n"
                  "|---|---|---|---|---|---|---|\n",
    "packages.md": "# Tailored packages (drafted, may be unsubmitted)\n\n"
                   "| Company | Role | Location | Term | Resume | Applied | Notes |\n"
                   "|---|---|---|---|---|---|---|\n",
}

def resolve():
    """(folder, mode): $JOBHUNT_DATA_DIR, else the clone layout, else ./job-hunt."""
    env = os.environ.get(ENV)
    if env:
        return Path(env).expanduser().resolve(), "env"
    if (ROOT / "config" / "preferences.yaml").exists():
        return ROOT, "legacy"
    return Path.cwd() / DEFAULT_NAME, "default"

def in_install(data, mode):
    """True when user data would land inside the plugin folder."""
    return mode != "legacy" and (data == ROOT or ROOT in data.parents)

def require(data, mode):
    """Exit with a plain message unless the data folder is usable."""
    if in_install(data, mode):
        sys.exit(f"Refusing to keep user data inside the plugin folder ({data}). "
                 f"Run from your own project folder or set {ENV}.")
    if not data.is_dir():
        sys.exit(f"No data folder at {data}. Run the setup skill, or: "
                 f"python3 {Path(__file__).resolve()} --init")

def init(data, mode):
    """Create missing folders and files; never overwrite an existing file."""
    if in_install(data, mode):
        require(data, mode)
    created = []
    for d in ("config", "state", "applications"):
        (data / d).mkdir(parents=True, exist_ok=True)
    for src in sorted((ROOT / "config").glob("*.example.yaml")):
        dst = data / "config" / src.name.replace(".example", "")
        if not dst.exists():
            shutil.copyfile(src, dst)
            created.append(str(dst))
    extras = {data / "applications" / "RESUME-TAILORING.md":
                  (ROOT / "RESUME-TAILORING.template.md").read_text()}
    extras.update({data / "applications" / n: body for n, body in TRACKERS.items()})
    if mode != "legacy":            # the clone ships its own .gitignore
        extras[data / ".gitignore"] = "*\n"
    (data / "applications" / "resumes").mkdir(exist_ok=True)
    for path, body in extras.items():
        if not path.exists():
            path.write_text(body)
            created.append(str(path))
    return created

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--init", action="store_true",
                    help="Create the folder, copy the example config, add a .gitignore.")
    args = ap.parse_args()
    data, mode = resolve()
    out = {"data": str(data), "mode": mode, "plugin_root": str(ROOT)}
    if args.init:
        out["created"] = init(data, mode)
    out["ready"] = (data / "config" / "preferences.yaml").exists() and not in_install(data, mode)
    print(json.dumps(out, indent=2))

if __name__ == "__main__":
    main()
