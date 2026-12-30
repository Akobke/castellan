#!/usr/bin/env bash
# Read-only cluster triage. Input: {"context": "..."}
command -v kubectl >/dev/null || { echo "kubectl is not installed."; exit 1; }
context=$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read() or "{}").get("context",""))')
[ -n "$context" ] || context=$(kubectl config current-context 2>/dev/null)
[ -n "$context" ] || { echo "No kubectl context is configured."; exit 1; }
k() { kubectl --context "$context" --request-timeout=15s "$@"; }
echo "Context: $context"
k version 2>&1 | tail -2 || exit 1
k get nodes -o wide || { echo "The cluster is not reachable."; exit 1; }
echo; echo "== Node problems"
k get nodes -o jsonpath='{range .items[*]}{.metadata.name}{range .status.conditions[*]} {.type}={.status}{end}{"\n"}{end}' |
  grep -E 'Ready=(False|Unknown)|Pressure=True' || echo none
echo; echo "== Pods that need attention"
k get pods -A --no-headers | awk '{split($3,r,"/"); if ($4!="Completed" && ($4!="Running" || r[1]!=r[2] || $5+0>5)) print}' | head -40 | grep . || echo none
echo; echo "== Rollouts not complete"
k get deploy,sts,ds -A --no-headers 2>/dev/null | awk '$2 !~ /^daemonset/ {split($3,r,"/"); if (r[1]!=r[2]) print}' | head -20 | grep . || echo none
echo; echo "== Volume claims not bound"
k get pvc -A --no-headers 2>/dev/null | awk '$3!="Bound"' | grep . || echo none
echo; echo "== Recent warnings"
k get events -A --field-selector type=Warning --sort-by=.lastTimestamp 2>/dev/null | tail -20
