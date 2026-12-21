"""The backend speaks English only: no CJK text in src/hiui/**/*.py, comments included.

The front end translates by the machine-readable codes the backend sends with each message.
"""

import re
from pathlib import Path

import hiui

#: CJK unified ideographs, CJK symbols and punctuation, full-width forms.
CJK = re.compile("[一-鿿　-〿＀-￯]")

PACKAGE = Path(hiui.__file__).parent


def test_backend_sources_have_no_cjk():
    files = sorted(PACKAGE.rglob("*.py"))
    assert any(f.parent != PACKAGE for f in files)  # the subpackages are checked too
    found = []
    for path in files:
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if CJK.search(line):
                found.append(f"{path.relative_to(PACKAGE)}:{no}: {line.strip()}")
    assert not found, "CJK text in the backend:\n" + "\n".join(found)
