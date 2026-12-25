"""Create a reviewed backend handoff archive without local data or secrets."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
STATIC_SUFFIXES = {".html", ".css", ".js", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".ico", ".woff2"}
SECRET_PATTERNS = (
    re.compile(rb"sk-(?:proj-|or-v1-)?[A-Za-z0-9_-]{24,}"),
    re.compile(rb"gh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
)


def release_files(root=ROOT):
    candidates = [root / name for name in ("main.py", "requirements.txt", "runtime.txt", "render.yaml")]
    candidates += list((root / "migrations").glob("[0-9][0-9][0-9]_*.sql"))
    for path in (root / "app").rglob("*"):
        relative = path.relative_to(root)
        if any(part in {"__pycache__", "uploads", "private_uploads"} or part.startswith(".")
               for part in relative.parts):
            continue
        if path.suffix == ".py" or (relative.parts[1] in {"static", "templates"} and path.suffix.lower() in STATIC_SUFFIXES):
            candidates.append(path)
    result = []
    for path in sorted(set(candidates)):
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("A required release file is missing or points outside the project.")
        result.append(path)
    return result


def create_archive(output: Path, root=ROOT):
    files = release_files(root)
    contents, manifest = [], {}
    for path in files:
        name = path.relative_to(root).as_posix()
        data = path.read_bytes()
        if any(pattern.search(data) for pattern in SECRET_PATTERNS):
            raise ValueError("Potential credential found in " + name + "; review before packaging.")
        contents.append((name, data))
        manifest[name] = sha256(data).hexdigest()
    contents.append(("RELEASE_MANIFEST.json", json.dumps(manifest, indent=2, sort_keys=True).encode()))
    with ZipFile(output, "x", compression=ZIP_DEFLATED) as archive:
        for name, data in contents:
            info = ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            archive.writestr(info, data)
    return len(files), sha256(output.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="New archive path")
    args = parser.parse_args()
    try:
        count, digest = create_archive(args.output)
    except (ValueError, OSError) as exc:
        print("Archive creation failed (" + type(exc).__name__ + "). Review inputs and output path.")
        return 1
    print(f"Packaged {count} files. SHA-256 {digest}")
    print("Review the archive and run staging checks before deploying.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
