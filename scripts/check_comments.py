import io
import json
import re
import subprocess
import sys
import tokenize
from html.parser import HTMLParser
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
JS = {"js", "jsx", "mjs", "cjs", "ts", "tsx", "mts", "cts", "json", "jsonc"}
EXTENSIONS = JS | {"py", "pyi", "html", "css", "yaml", "yml", "toml", "example", "dockerfile"}
CONFIG_FILES = {"uv.lock", ".dockerignore", ".gitignore", "CODEOWNERS"}
QUOTED = r''' "(?:\\.|[^"\\])*" | '(?:\\.|[^'\\])*' '''
CSS = re.compile(QUOTED + r"| (/\*.*?\*/)", re.S | re.X)
ENV = re.compile(QUOTED + r"| (\#.*)", re.X)


class Markup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.lines = []
        self.scripts = []
        self.script_type = "js"

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.script_type = "json" if dict(attrs).get("type") == "application/json" else "js"

    def handle_comment(self, data):
        self.lines.append(self.getpos()[0])

    def handle_data(self, data):
        offset = self.getpos()[0] - 1
        if self.cdata_elem == "script" and data.strip():
            self.scripts.append((offset, self.script_type, data))
        if self.cdata_elem == "style":
            self.lines.extend(offset + line for line in matches(CSS, data))


def matches(pattern, source):
    return [source.count("\n", 0, m.start()) + 1 for m in pattern.finditer(source) if m.group(1)]


def hash_comments(path, source):
    if path.suffix in {".py", ".pyi", ".toml", ".lock"}:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type != tokenize.COMMENT:
                continue
            line = token.start[0]
            if path.suffix == ".py" and token.start == (1, 0) and token.string.startswith("#!"):
                continue
            if path.suffix == ".py" and line <= 2 and re.fullmatch(r"\s*#\s*(?:-\*-\s*)?coding[:=]\s*[\w.-]+(?:\s*-\*-)?\s*", token.line):
                continue
            yield line
    elif path.suffix in {".yaml", ".yml"}:
        scalars = iter(t for t in yaml.scan(source) if isinstance(t, yaml.ScalarToken))
        token = next(scalars, None)
        for m in re.finditer(r"(?<!\S)#", source):
            while token and token.end_mark.index <= m.start():
                token = next(scalars, None)
            if token and token.start_mark.index <= m.start():
                if token.style not in ("|", ">") or "\n" in source[token.start_mark.index:m.start()]:
                    continue
            yield source.count("\n", 0, m.start()) + 1
    elif path.name.startswith("Dockerfile") or path.suffix == ".dockerfile":
        for line, value in enumerate(source.splitlines(), 1):
            if value.lstrip().startswith("#") and not re.fullmatch(r"#\s*(syntax|escape|check)\s*=\s*\S+", value):
                yield line
    elif path.name in {".dockerignore", ".gitignore", "CODEOWNERS"}:
        yield from (n for n, value in enumerate(source.splitlines(), 1) if value.lstrip().startswith("#"))
    elif path.suffix == ".example":
        yield from matches(ENV, source)


def violations(files):
    scripts = []
    for name, source in files:
        path = Path(name)
        ext = path.suffix.lstrip(".").lower()
        if ext in JS:
            scripts.append((name, 0, ext, source))
        elif ext == "html":
            page = Markup()
            page.feed(source)
            page.close()
            scripts.extend((name, *entry) for entry in page.scripts)
            for line in page.lines:
                yield name, line
        else:
            lines = matches(CSS, source) if ext == "css" else hash_comments(path, source)
            for line in lines:
                yield name, line
    if scripts:
        inputs = [dict(name=name, extension=ext, source=source) for name, _, ext, source in scripts]
        result = subprocess.run(["node", ROOT / "frontend/scripts/comment-lines.mjs"],
                                input=json.dumps(inputs), text=True, stdout=subprocess.PIPE, check=True)
        for (name, offset, _, _), lines in zip(scripts, json.loads(result.stdout), strict=True):
            for line in lines:
                yield name, offset + line


def tracked_files():
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0")
    for name in names:
        path = ROOT / name
        if not path.is_file() or path.is_symlink():
            continue
        if path.suffix.lstrip(".").lower() in EXTENSIONS or path.name in CONFIG_FILES or path.name.startswith("Dockerfile"):
            yield name, path.read_text(encoding="utf-8-sig")


def main(files):
    errors = sorted(set(violations(files)))
    for name, line in errors:
        print(f"{name}:{line}: Remove the comment and check AGENTS.md. Move explanations to documentation.")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main(tracked_files()))
