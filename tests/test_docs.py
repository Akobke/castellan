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


def test_source_parses_on_the_oldest_supported_python():
    """Python 3.12 allows backslashes and reused quotes inside f-strings; 3.11 does not."""
    import shutil
    import subprocess

    old = next((p for p in ("python3.11", "/usr/bin/python3") if (w := shutil.which(p)) and subprocess.run(
        [w, "-c", "import sys; sys.exit(sys.version_info >= (3, 12))"]).returncode == 0), None)
    if not old:
        pytest.skip("no Python older than 3.12 here")
    files = [str(f) for folder in ("castellan", "tests", "scripts") for f in (ROOT / folder).rglob("*.py")]
    done = subprocess.run([old, "-c", "import ast,sys\nfor f in sys.argv[1:]: ast.parse(open(f, encoding='utf-8').read(), f)", *files], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-600:]
