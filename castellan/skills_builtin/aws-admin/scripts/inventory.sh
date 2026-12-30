#!/usr/bin/env bash
# Read-only account overview. Input: {"profile": "...", "region": "..."}
command -v aws >/dev/null || { echo "The AWS CLI is not installed."; exit 1; }
input=$(cat)
arg() { python3 -c 'import json,sys; print(json.loads(sys.argv[1] or "{}").get(sys.argv[2],""))' "$input" "$1"; }
profile=$(arg profile); region=$(arg region)
[ -n "$profile" ] && export AWS_PROFILE="$profile"
[ -n "$region" ] && export AWS_DEFAULT_REGION="$region" AWS_REGION="$region"
export AWS_PAGER="" AWS_MAX_ATTEMPTS=2
aws sts get-caller-identity --output table || { echo "No working credentials. The owner needs to sign in (aws sso login or aws configure)."; exit 1; }
echo "Region: ${AWS_REGION:-$(aws configure get region || echo 'not set')}"
show() { echo; echo "== $1"; shift; "$@" --output table 2>&1 | head -60; }
show "EC2 instances" aws ec2 describe-instances --query 'Reservations[].Instances[].{Id:InstanceId,Type:InstanceType,State:State.Name,Name:Tags[?Key==`Name`]|[0].Value,IP:PublicIpAddress}'
show "Load balancers" aws elbv2 describe-load-balancers --query 'LoadBalancers[].{Name:LoadBalancerName,Type:Type,Scheme:Scheme,State:State.Code}'
show "Databases" aws rds describe-db-instances --query 'DBInstances[].{Id:DBInstanceIdentifier,Engine:Engine,Class:DBInstanceClass,Status:DBInstanceStatus,Public:PubliclyAccessible}'
show "Buckets (all regions)" aws s3api list-buckets --query 'Buckets[].{Name:Name,Created:CreationDate}'
show "Alarms firing" aws cloudwatch describe-alarms --state-value ALARM --query 'MetricAlarms[].{Name:AlarmName,Reason:StateReason}'
show "Unattached volumes (still billed)" aws ec2 describe-volumes --filters Name=status,Values=available --query 'Volumes[].{Id:VolumeId,GB:Size,Created:CreateTime}'
