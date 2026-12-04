"""Stamp every local script, module import and stylesheet under docs/ with ?v=<hash of the site's code>.

GitHub Pages lets browsers keep files for 10 minutes. With one version for the whole site, any change
gives every file a new URL, so a reload always gets the new code (and every module is still loaded
once, since they all share the same version). Runs from the pre-commit hook; safe to run any time.

    python tools/stamp_versions.py          # rewrite the files, print the version
    python tools/stamp_versions.py --check  # exit 1 if anything is out of date
"""
import hashlib
import re
import sys
from pathlib import Path

DOCS = Path(__file__).resolve().parent.parent / 'docs'
SKIP = {'mockups'}

VERSION_RE = re.compile(r"\?v=[\w.]*|'\w*'(?=; // site-version)")
# The page's own version, checked against docs/version.txt when it loads (the inline script in index/deck/decks.html).
PAGE_VERSION = re.compile(r"'\w*'(?=; // site-version)")
# import ... from './x.js'  /  import('./x.js')  /  export ... from '../x.js'  (relative only)
JS_IMPORT = re.compile(r"""((?:\bfrom|\bimport)\s*\(?\s*['"])(\.{1,2}/[^'"?]+\.js)(\?v=[\w.]*)?(['"])""")
# src="js/..js" / href="css/..css" in HTML (local paths only)
HTML_ASSET = re.compile(r"""((?:src|href)=")((?!https?:|//)[^"?]+\.(?:js|css))(\?v=[\w.]*)?(")""")


def site_files():
    for p in sorted(DOCS.rglob('*')):
        if p.suffix in ('.js', '.mjs', '.css', '.html') and not SKIP.intersection(p.relative_to(DOCS).parts):
            yield p


def site_version(files):
    h = hashlib.sha1()
    for p in files:
        h.update(str(p.relative_to(DOCS)).encode())
        h.update(VERSION_RE.sub('', p.read_text(encoding='utf-8')).encode())
    return h.hexdigest()[:8]


def stamp(text, suffix, v):
    pattern = HTML_ASSET if suffix == '.html' else JS_IMPORT if suffix in ('.js', '.mjs') else None
    if suffix == '.html':
        text = PAGE_VERSION.sub(f"'{v}'", text)
    return pattern.sub(lambda m: f'{m[1]}{m[2]}?v={v}{m[4]}', text) if pattern else text


def main(check=False):
    files = list(site_files())
    v = site_version(files)
    stale = []
    for p in files:
        old = p.read_text(encoding='utf-8')
        new = stamp(old, p.suffix, v)
        if new != old:
            stale.append(p)
            if not check:
                p.write_bytes(new.encode('utf-8'))
    vfile = DOCS / 'version.txt'
    if (vfile.read_text().strip() if vfile.exists() else '') != v:
        stale.append(vfile)
        if not check:
            vfile.write_text(v + '\n')
    for p in stale:
        print(p.relative_to(DOCS.parent).as_posix())
    print(f'version {v}', file=sys.stderr)
    return 1 if check and stale else 0


if __name__ == '__main__':
    sys.exit(main('--check' in sys.argv))
