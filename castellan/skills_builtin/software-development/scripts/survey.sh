#!/usr/bin/env bash
# Read-only repository survey. Input: {"path": "..."}
path=$(python3 -c 'import json,os,sys; print(os.path.expanduser(json.loads(sys.stdin.read() or "{}").get("path",".")))')
cd "$path" 2>/dev/null || { echo "No folder at $path"; exit 1; }
root=$(git rev-parse --show-toplevel 2>/dev/null) || { echo "$path is not in a Git repository"; ls -la | head -40; exit 0; }
cd "$root" || exit 1
echo "== $root"; git status -sb | head -20; git remote -v | sed -E 's#//[^/@]*@#//#' | sort -u
echo; echo "== Recent commits"; git log --oneline -8 2>/dev/null
echo; echo "== Files by type"; git ls-files | sed -nE 's/.*\.([A-Za-z0-9]+)$/\1/p' | sort | uniq -c | sort -rn | head -8
echo; echo "== Layout"; git ls-files | cut -d/ -f1 | sort | uniq -c | sort -rn | head -25
echo; echo "== Read first"
git ls-files | grep -iE '(^|/)(README|CONTRIBUTING|AGENTS|CLAUDE)(\.[a-z]+)?$|(^|/)docs/[^/]*\.md$' | head -12
echo; echo "== Build and test"
for f in Makefile justfile Taskfile.yml package.json pyproject.toml tox.ini Cargo.toml go.mod pom.xml build.gradle build.gradle.kts CMakeLists.txt Gemfile composer.json; do
  [ -f "$f" ] && echo "$f"
done
[ -f package.json ] && python3 -c 'import json; [print("  npm run", k, "->", v) for k, v in json.load(open("package.json")).get("scripts", {}).items()]' 2>/dev/null
[ -f Makefile ] && grep -oE '^[a-zA-Z][a-zA-Z0-9_-]*:' Makefile | sort -u | head -20 | sed 's/^/  make /; s/:$//'
echo; echo "== CI"; git ls-files | grep -E '^(\.github/workflows/|\.gitlab-ci\.yml|\.circleci/|Jenkinsfile|azure-pipelines)' | head || true
exit 0
