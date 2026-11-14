#!/usr/bin/env bash
# Delete the capstone AWS resources (everything tagged project=capstone).
#   ./teardown.sh --yes          delete cluster resources; KEEP the audit bucket and budget
#   ./teardown.sh --yes --all    also delete the S3 audit bucket (audit logs!) and the budget
#   DRY_RUN=1 ./teardown.sh --yes   only print the delete commands
source "$(dirname "$0")/lib.sh"

[[ "${1:-}" == "--yes" ]] || { sed -n '2,5p' "$0"; exit 1; }
ALL=false; [[ "${2:-}" == "--all" ]] && ALL=true
dry() { [[ "${DRY_RUN:-0}" == 1 ]]; }

log "Worker ASG $ASG_NAME (terminates its instances)"
if [[ $(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names "$ASG_NAME" \
        --query 'length(AutoScalingGroups)' --output text) == 1 ]]; then
  run aws autoscaling delete-auto-scaling-group --auto-scaling-group-name "$ASG_NAME" --force-delete
  dry || until [[ $(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names "$ASG_NAME" \
                   --query 'length(AutoScalingGroups)' --output text) == 0 ]]; do sleep 10; done
fi

log "Launch template $LT_NAME"
aws ec2 describe-launch-templates --launch-template-names "$LT_NAME" >/dev/null 2>&1 && \
  run aws ec2 delete-launch-template --launch-template-name "$LT_NAME" >/dev/null

log "Instances tagged project=capstone"
ids=$(aws ec2 describe-instances --filters "Name=tag:$PROJECT_TAG_KEY,Values=$PROJECT_TAG_VALUE" \
      Name=instance-state-name,Values=pending,running,stopping,stopped --query 'Reservations[].Instances[].InstanceId' --output text)
if [[ -n "$ids" ]]; then
  run aws ec2 terminate-instances --instance-ids $ids >/dev/null
  dry || aws ec2 wait instance-terminated --instance-ids $ids
fi

log "Elastic IPs tagged project=capstone"
for alloc in $(aws ec2 describe-addresses --filters "Name=tag:$PROJECT_TAG_KEY,Values=$PROJECT_TAG_VALUE" \
               --query 'Addresses[].AllocationId' --output text); do
  run aws ec2 release-address --allocation-id "$alloc"
done

log "Unattached EBS volumes tagged project=capstone"
for vol in $(aws ec2 describe-volumes --filters "Name=tag:$PROJECT_TAG_KEY,Values=$PROJECT_TAG_VALUE" \
             Name=status,Values=available --query 'Volumes[].VolumeId' --output text); do
  run aws ec2 delete-volume --volume-id "$vol"
done

log "Security group $SG_NAME"
sg=$(aws ec2 describe-security-groups --filters Name=group-name,Values="$SG_NAME" --query 'SecurityGroups[0].GroupId' --output text)
if [[ "$sg" == sg-* ]]; then
  for _ in 1 2 3 4 5 6; do   # network interfaces can take a minute to detach
    run aws ec2 delete-security-group --group-id "$sg" && break || { dry && break; sleep 15; }
  done
fi

log "Key pair $KEY_NAME"
if aws ec2 describe-key-pairs --key-names "$KEY_NAME" >/dev/null 2>&1; then
  run aws ec2 delete-key-pair --key-name "$KEY_NAME" >/dev/null
  dry || rm -f "$KEY_FILE"
fi

log "IAM role + instance profile $ROLE_NAME"
if aws iam get-instance-profile --instance-profile-name "$ROLE_NAME" >/dev/null 2>&1; then
  aws iam get-instance-profile --instance-profile-name "$ROLE_NAME" --query 'InstanceProfile.Roles[].RoleName' \
    --output text | grep -q "$ROLE_NAME" && \
    run aws iam remove-role-from-instance-profile --instance-profile-name "$ROLE_NAME" --role-name "$ROLE_NAME"
  run aws iam delete-instance-profile --instance-profile-name "$ROLE_NAME"
fi
if aws iam get-role --role-name "$ROLE_NAME" >/dev/null 2>&1; then
  run aws iam delete-role-policy --role-name "$ROLE_NAME" --policy-name capstone-ec2-policy || true
  run aws iam delete-role --role-name "$ROLE_NAME"
fi

if $ALL; then
  log "S3 audit bucket $BUCKET (all audit logs are deleted)"
  aws s3api head-bucket --bucket "$BUCKET" 2>/dev/null && run aws s3 rb "s3://$BUCKET" --force
  log "Budget $BUDGET_NAME"
  account=$(aws sts get-caller-identity --query Account --output text)
  aws budgets describe-budget --account-id "$account" --budget-name "$BUDGET_NAME" >/dev/null 2>&1 && \
    run aws budgets delete-budget --account-id "$account" --budget-name "$BUDGET_NAME"
else
  log "Kept: S3 bucket $BUCKET and budget $BUDGET_NAME (use --all to delete them)"
fi

dry || { grep -E '^(BUCKET|GRAFANA_PASSWORD)=' "$STATE_FILE" > "$STATE_FILE.tmp" 2>/dev/null || true; mv -f "$STATE_FILE.tmp" "$STATE_FILE" 2>/dev/null || true; }
log "Resources still tagged project=capstone (deleted ones can linger here for a while):"
aws resourcegroupstaggingapi get-resources --tag-filters "Key=$PROJECT_TAG_KEY,Values=$PROJECT_TAG_VALUE" \
  --query 'ResourceTagMappingList[].ResourceARN' --output text
