"""Check all local Markdown links and anchors in the release tree."""

from pathlib import Path
from urllib.parse import unquote, urlsplit
import re

app = Path(__file__).resolve().parents[1]
root = app.parent
files = sorted(
    p
    for p in root.rglob("*.md")
    if not set(p.relative_to(root).parts)
    & {".git", "artifacts", "dist", "test-results", "node_modules"}
)
link = re.compile(r"\[[^\]\n]*\]\(([^\s)]+)(?:\s+[^)]*)?\)")
seen = 0
errors = []


def body(path):
    return re.sub(
        r"^(?:```|~~~).*?^(?:```|~~~)[ \t]*$", "", path.read_text(), flags=re.S | re.M
    )


def slugs(path):
    output = set()
    for line in body(path).splitlines():
        heading = re.match(r"^#{1,6}\s+(.+?)\s*#*\s*$", line)
        if heading:
            text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", heading[1].lower())
            slug = re.sub(r"[^\w\- ]", "", text).replace(" ", "-")
            num, item = 0, slug
            while item in output:
                num += 1
                item = slug + "-" + str(num)
            output.add(item)
    return output


for path in files:
    for target in link.findall(body(path)):
        url = urlsplit(target)
        if url.scheme or url.netloc:
            continue
        dest = (path.parent / unquote(url.path)).resolve() if url.path else path
        seen += 1
        if dest != root and root not in dest.parents:
            errors.append((path, "outside repository"))
        elif not dest.exists():
            errors.append((path, target))
        elif (
            dest.suffix == ".md"
            and url.fragment
            and unquote(url.fragment) not in slugs(dest)
        ):
            errors.append((path, target))
for path, target in errors:
    print(path.relative_to(root), target)
print(len(files), "Markdown files,", seen, "local links,", len(errors), "errors")
if errors:
    raise SystemExit(1)
