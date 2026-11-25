#!/usr/bin/env bash
# Pilot AWS prerequisites (approved 2026-11-22). Never prints credentials.
#   ./scripts/pilot_aws.sh apply    inline policy capstone-pilot-asg on capstone-ec2-role (ASG-scoped) + detailed monitoring on the server
#   ./scripts/pilot_aws.sh apply-faults  inline policy capstone-pilot-faults: ec2:StopInstances on capstone-workers instances (final fault phase)
#   ./scripts/pilot_aws.sh remove   delete both inline policies + detailed monitoring off   (pilot finish)
#   ./scripts/pilot_aws.sh show
set -euo pipefail
R=ap-south-1
ACCT=$(aws sts get-caller-identity --query Account --output text)
ASG_ARN="arn:aws:autoscaling:$R:$ACCT:autoScalingGroup:*:autoScalingGroupName/capstone-workers"
SERVER=$(aws ec2 describe-instances --region $R --filters Name=tag:project,Values=capstone Name=instance-state-name,Values=running \
  "Name=instance-type,Values=m7i-flex.large" --query 'Reservations[0].Instances[0].InstanceId' --output text)
case "${1:-show}" in
  apply)
    aws iam put-role-policy --role-name capstone-ec2-role --policy-name capstone-pilot-asg --policy-document "{
      \"Version\": \"2012-10-17\",
      \"Statement\": [{\"Sid\": \"PilotTargetTrackingCapstoneWorkersOnly\", \"Effect\": \"Allow\",
        \"Action\": [\"autoscaling:PutScalingPolicy\", \"autoscaling:DeletePolicy\", \"autoscaling:SetInstanceProtection\"],
        \"Resource\": \"$ASG_ARN\"}]}"
    aws ec2 monitor-instances --region $R --instance-ids "$SERVER" --query 'InstanceMonitorings[0].Monitoring.State' --output text
    echo "applied: capstone-pilot-asg (ASG-scoped) + detailed monitoring on the server" ;;
  apply-faults)
    # Final fault phase only (stop-node in the in-cluster driver, docs/final_protocol.md section 9, approved 2026-11-25
    # as "stop-node in the fault phase"): ec2:StopInstances, only on instances the ASG capstone-workers owns.
    aws iam put-role-policy --role-name capstone-ec2-role --policy-name capstone-pilot-faults --policy-document "{
      \"Version\": \"2012-10-17\",
      \"Statement\": [{\"Sid\": \"FaultPhaseStopCapstoneWorkersOnly\", \"Effect\": \"Allow\",
        \"Action\": [\"ec2:StopInstances\"], \"Resource\": \"arn:aws:ec2:$R:$ACCT:instance/*\",
        \"Condition\": {\"StringEquals\": {\"aws:ResourceTag/aws:autoscaling:groupName\": \"capstone-workers\"}}}]}"
    echo "applied: capstone-pilot-faults (ec2:StopInstances on capstone-workers instances only)" ;;
  remove)
    aws iam delete-role-policy --role-name capstone-ec2-role --policy-name capstone-pilot-faults 2>/dev/null && echo "deleted capstone-pilot-faults" || echo "capstone-pilot-faults not present"
    aws iam delete-role-policy --role-name capstone-ec2-role --policy-name capstone-pilot-asg 2>/dev/null && echo "deleted capstone-pilot-asg" || echo "capstone-pilot-asg not present"
    aws ec2 unmonitor-instances --region $R --instance-ids "$SERVER" --query 'InstanceMonitorings[0].Monitoring.State' --output text ;;
  show)
    aws iam list-role-policies --role-name capstone-ec2-role --query PolicyNames --output text
    aws ec2 describe-instances --region $R --instance-ids "$SERVER" --query 'Reservations[0].Instances[0].Monitoring.State' --output text ;;
esac
