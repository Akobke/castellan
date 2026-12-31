"""Print the packages pyproject.toml asks for: the program's own and those of the named extras, or with --only just the extras."""
import sys
import tomllib
from pathlib import Path

project = tomllib.loads((Path(__file__).parent / "pyproject.toml").read_text())["project"]
extras = [n for n in sys.argv[1:] if n != "--only"]
print("\n".join(([] if "--only" in sys.argv else project["dependencies"]) + [p for e in extras for p in project["optional-dependencies"][e]]))
