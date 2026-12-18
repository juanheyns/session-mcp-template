#!/usr/bin/env python3
"""Rename the template from `myservice` to your tool's name, in one step.

    python scripts/rename.py fernhill "Fernhill Tickets"

- the command:       myservice      -> fernhill     (and myservice-mcp -> fernhill-mcp)
- the package:       src/myservice  -> src/fernhill
- the env prefix:    MYSERVICE_     -> FERNHILL_
- the title:         Demo Notes     -> Fernhill Tickets   (settings.TITLE, if you give one)

Then reinstall, so the old commands go away:  pip uninstall -y myservice && pip install -e '.[test]'
"""
import pathlib
import re
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
OLD = "myservice"
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "build", "dist", ".pytest_cache", "__pycache__"}
TEXT = {".py", ".toml", ".md", ".txt", ".cfg", ".ini", ".json", ".yml", ".yaml", ".plist"}


def files():
    for p in ROOT.rglob("*"):
        if p.is_file() and p.suffix in TEXT and not SKIP_DIRS & set(p.relative_to(ROOT).parts):
            yield p


def rewrite(text: str, name: str, package: str, env: str, camel: str) -> str:
    text = text.replace("MYSERVICE", env)
    text = text.replace("MyService", camel)
    # The package where Python sees it: imports, `-m`, dotted paths, the src folder.
    text = re.sub(rf"\b(from|import)\s+{OLD}\b", rf"\1 {package}", text)
    text = re.sub(rf"-m\s+{OLD}\b", f"-m {package}", text)
    text = re.sub(rf"\b{OLD}(?=\.(core|settings|api|tools|events|__main__)\b)", package, text)
    text = re.sub(rf"\bsrc/{OLD}\b", f"src/{package}", text)
    text = re.sub(rf'(=\s*"){OLD}(\.core\.)', rf"\g<1>{package}\2", text)
    # Everything else is the command or the project name.
    return re.sub(rf"\b{OLD}\b", name, text)


def main():
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    name = sys.argv[1].strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,40}", name) or name.endswith("-") or "--" in name:
        sys.exit("The name is lowercase letters, digits and single hyphens, starting with a letter: e.g. fernhill-tickets")
    if name == OLD:
        sys.exit("That is the template's own name.")
    src = ROOT / "src" / OLD
    if not src.is_dir():
        sys.exit(f"{src} is not there: this copy is already renamed.")
    package = name.replace("-", "_")
    env = package.upper()
    camel = "".join(part.capitalize() for part in name.split("-"))

    changed = 0
    for p in files():
        if p.resolve() == pathlib.Path(__file__).resolve() or p.name == "SKILL.md":
            continue  # the skill describes the rename itself, with placeholders
        before = p.read_text()
        after = rewrite(before, name, package, env, camel)
        if len(sys.argv) == 3 and p.name == "settings.py" and p.parent == src:
            after = re.sub(r'TITLE = ".*?"', f'TITLE = "{sys.argv[2]}"', after, count=1)
        if after != before:
            p.write_text(after)
            changed += 1
    shutil.move(str(src), str(ROOT / "src" / package))
    for egg in (ROOT / "src").glob(f"{OLD}.egg-info"):
        shutil.rmtree(egg)
    print(f"Renamed to {name} (package {package}, env {env}_) in {changed} files.\n"
          f"Now reinstall:  pip uninstall -y {OLD} && pip install -e '.[test]'")


if __name__ == "__main__":
    main()
