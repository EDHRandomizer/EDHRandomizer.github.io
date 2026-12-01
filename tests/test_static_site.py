"""
Static checks for the website (docs/): every local module import, script and stylesheet
must exist. A single missing ES-module import silently kills a whole page, so this
catches it before deploy.
"""

import re
from pathlib import Path

import pytest

DOCS = Path(__file__).resolve().parent.parent / 'docs'
IMPORT_RE = re.compile(r"""(?:import\s[^'"]*?from\s*|import\s*\(\s*|^\s*import\s+)['"](\.{1,2}/[^'"]+)['"]""", re.M)
TAG_RE = re.compile(r"""<(?:script|link)\b[^>]*?(?:src|href)=["']((?!https?:|//|#|data:)[^"']+)["']""", re.I)


def local_refs(path: Path):
    text = path.read_text(encoding='utf-8', errors='replace')
    refs = IMPORT_RE.findall(text)
    if path.suffix == '.html':
        refs += [r for r in TAG_RE.findall(text) if r.endswith(('.js', '.css'))]
    return refs


FILES = sorted(p for p in DOCS.rglob('*') if p.suffix in ('.js', '.html'))


@pytest.mark.parametrize('path', FILES, ids=lambda p: str(p.relative_to(DOCS)))
def test_every_local_import_exists(path):
    missing = []
    for ref in local_refs(path):
        target = (path.parent / ref.split('?')[0].split('#')[0]).resolve()
        if not target.exists():
            missing.append(ref)
    assert not missing, f'{path.relative_to(DOCS)} references missing files: {missing}'


def test_pages_point_at_the_shared_api_base():
    offenders = [p.name for p in FILES if 'edhrandomizer-api.vercel.app' in p.read_text(encoding='utf-8', errors='replace')
                 and p.name != 'apiBase.js']
    assert not offenders, f'hard-coded production API URL in {offenders}; import API_BASE from js/apiBase.js'
