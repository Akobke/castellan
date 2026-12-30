---
name: kubernetes-admin
description: Operate and debug Kubernetes clusters with kubectl and Helm - failing pods, rollouts, nodes, networking, storage and manifests.
tools:
  - name: triage
    description: Read-only cluster triage - context, node conditions, pods that are not healthy, recent warnings, pending volumes and stuck rollouts.
    script: scripts/triage.sh
    parameters: {type: object, properties: {context: {type: string, description: "kubectl context (default: current)"}}}
---

# Kubernetes administration

Always confirm the target first: `kubectl config current-context`. Pass `--context` explicitly in every command that changes something.
Then run `kubernetes_admin__triage`.

## From symptom to cause
| Status | Look at |
|---|---|
| CrashLoopBackOff | `kubectl logs POD --previous`, exit code in `describe`; 137 is usually the memory limit |
| ImagePullBackOff | image name and tag, pull secret in the same namespace |
| Pending | events in `describe pod`: resources, taints, affinity, unbound volume claim |
| Running but no traffic | `kubectl get endpointslices -l kubernetes.io/service-name=SVC`: empty means the selector or readiness probe is wrong |
| Terminating forever | finalizers; find the controller that owns them before you remove any |

## Changing things
- Find the source of truth. If Helm (`helm list -A`), Argo CD or Flux owns an object, change it there; a direct edit is reverted.
- Preview: `kubectl diff -f FILE`, `helm diff upgrade` or `helm template`. Validate: `kubectl apply --dry-run=server -f FILE`.
- Apply, then `kubectl rollout status deploy/X --timeout=5m`. If it fails: `kubectl rollout undo deploy/X`.
- Set requests and a memory limit, readiness probes, and at least two replicas for anything that must stay up.
- Draining a node: check PodDisruptionBudgets, then `kubectl drain NODE --ignore-daemonsets --delete-emptydir-data`. Uncordon afterwards.
- Deleting a namespace or PersistentVolumeClaim can destroy data, depending on the reclaim policy. Check that first.
