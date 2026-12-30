---
name: aws-admin
description: Inspect and manage AWS accounts with the AWS CLI - identity, EC2, S3, IAM, networking, logs and cost checks.
tools:
  - name: inventory
    description: Read-only look at an AWS account - who is signed in, running instances, buckets, load balancers, databases and alarms in one region.
    script: scripts/inventory.sh
    parameters: {type: object, properties: {profile: {type: string}, region: {type: string}}}
---

# AWS administration

Run `aws_admin__inventory` first. It shows the account and identity in use. Name the account and region in every report.

## Credentials
Use profiles or SSO (`aws sso login --profile X`), or an instance role on EC2. Never print keys or write them into files, skills or memory.
If no credentials work, ask the owner to sign in; do not search the disk for keys.

## Working safely
- Pass `--region` and `--profile` explicitly. Most "missing" resources are in another region.
- Look before you change: `describe-*`, then `--dry-run` where EC2 offers it.
- Money: new instances, NAT gateways, load balancers, databases, public IPv4 addresses and cross-region traffic cost money continuously.
  Tell the owner the expected monthly cost before you create any of them, and tag what you create with `created-by=castellan`.
- Hard to undo: terminating instances, deleting volumes, snapshots, buckets or KMS keys, and replacing security group rules. Snapshot first.
- If Terraform or CloudFormation manages it (check tags and `aws cloudformation describe-stack-resources`), change it there.

## Quick answers
- Access denied: `aws sts get-caller-identity`, then `aws iam simulate-principal-policy`. An explicit deny or an organization policy wins.
- Instance unreachable: status checks, security group, network ACL, route table, then `aws ssm start-session` as a way in without SSH.
- What happened: `aws logs tail GROUP --since 1h`; who did it: `aws cloudtrail lookup-events`.
- What it costs: `aws ce get-cost-and-usage` (each request costs $0.01).
