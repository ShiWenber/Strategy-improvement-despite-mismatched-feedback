"""Package an explicit allowlist of paper code, records and outputs."""
import argparse
import json
from pathlib import Path
import zipfile

from experiments.direct_reciprocity.workspace import PAPER, ROOT
from .reproduce import paper_files, preflight, read


def bundle_files(workspace):
    files = paper_files(workspace)
    files["output/INPUT_MANIFEST.json"] = workspace / "INPUT_MANIFEST.json"
    for name in ("README.md", "pyproject.toml", "uv.lock", ".python-version", ".env.example"):
        files[name] = ROOT / name
    for directory in ("experiments", "tools", "tests"):
        for source in (ROOT / directory).rglob("*.py"):
            files[source.relative_to(ROOT).as_posix()] = source
    for name, path in files.items():
        if not path.is_file() or path.is_symlink():
            raise FileNotFoundError(path)
        if ".." in Path(name).parts or path.name == ".env" or path.suffix in {".key", ".pem"} or ".git" in path.parts:
            raise ValueError("Unexpected non-reproduction file in bundle")
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=PAPER)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/direct_reciprocity_paper_20261013.zip")
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    report = read(workspace / "RUN_REPORT.json")
    if (report["status"] != "passed" or report.get("requested_steps") != "all"
            or not any(step["name"] == "10_cached_labels" and step["exit_code"] == 0
                       for step in report.get("steps", []))):
        raise ValueError("Complete the offline reproduction successfully before packaging")
    preflight(workspace)
    files = bundle_files(workspace)
    prefix = "direct_reciprocity_paper_20261013"
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name, path in sorted(files.items()):
            archive.write(path, prefix + "/" + name)
    print(json.dumps({"output": str(output), "files": len(files), "bytes": output.stat().st_size}))


if __name__ == "__main__":
    main()
