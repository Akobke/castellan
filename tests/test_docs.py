import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import make_docs  # noqa: E402


@pytest.mark.parametrize("file", make_docs.TABLES)
def test_reference_tables_are_current(file):
    assert make_docs.render(file) == (ROOT / file).read_text(), "run: python scripts/make_docs.py"


def test_links_between_documents_work():
    for page in [*ROOT.glob("*.md"), *(ROOT / "docs").glob("*.md")]:
        for link in re.findall(r"\]\((?!https?:|#)([^)#]+)", page.read_text()):
            assert (page.parent / link).exists(), f"{page.name}: {link}"
