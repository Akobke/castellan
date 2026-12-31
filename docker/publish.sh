#!/usr/bin/env bash
# Pushes the tested images of one release and joins the processor types under one name. Used by .github/workflows/image.yml.
#   docker/publish.sh <repository> <version>      expects the local images castellan:<plain|browser>-<amd64|arm64>
set -euo pipefail
repository=$1 version=$2
here=$(sed -n 's/^version = "\(.*\)"/\1/p' "$(dirname "${BASH_SOURCE[0]}")/../pyproject.toml")
[ "$here" = "$version" ] || { echo "error: the tag says $version, but pyproject.toml says $here" >&2; exit 1; }
for variant in plain browser; do
  suffix=""; [ $variant = plain ] || suffix=-browser
  parts=()
  for arch in amd64 arm64; do
    docker tag "castellan:$variant-$arch" "$repository:$version$suffix-$arch"
    docker push -q "$repository:$version$suffix-$arch"
    parts+=("$repository:$version$suffix-$arch")
  done
  names=(-t "$repository:$version$suffix")
  case $version in *-*) ;; *) names+=(-t "$repository:latest$suffix") ;; esac  # a trial version does not become the latest
  docker buildx imagetools create "${names[@]}" "${parts[@]}"
done
