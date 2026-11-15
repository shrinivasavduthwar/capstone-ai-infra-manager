#!/usr/bin/env bash
# Staged AWS + k3s setup for the capstone. Run from WSL, one stage at a time:
#   ./setup.sh <stage>            run a stage (prints every changing command first)
#   DRY_RUN=1 ./setup.sh <stage>  only print the changing commands
# Stages, in order: prices budget network iam server kubeconfig monitoring workers s3 app
# Day-to-day:       status stop start
#                   network [--range24] [--add]   re-allow my IP (/32) or my /24 after an IP
#                                         change; --add keeps the ranges already allowed
# Every stage is safe to re-run.
source "$(dirname "$0")/lib.sh"

stage_prices() {  # read-only: real on-demand prices from the AWS Pricing API
  local od='.[] | fromjson | .terms.OnDemand[].priceDimensions[] | "  \(.pricePerUnit.USD) USD per \(.unit)  (\(.description))"'
  local P="aws pricing get-products --region ap-south-1 --query PriceList[] --output json"
  local R="Type=TERM_MATCH,Field=regionCode,Value=$AWS_DEFAULT_REGION"
  for t in "$SERVER_TYPE" "$WORKER_TYPE"; do
    log "EC2 $t (Linux, on-demand)"
    $P --service-code AmazonEC2 --filters "$R" Type=TERM_MATCH,Field=instanceType,Value=$t \
      Type=TERM_MATCH,Field=operatingSystem,Value=Linux Type=TERM_MATCH,Field=tenancy,Value=Shared \
      Type=TERM_MATCH,Field=preInstalledSw,Value=NA Type=TERM_MATCH,Field=capacitystatus,Value=Used | jq -r "$od"
  done
  log "EBS gp3"
  $P --service-code AmazonEC2 --filters "$R" Type=TERM_MATCH,Field=volumeApiName,Value=gp3 \
    Type=TERM_MATCH,Field=productFamily,Value=Storage | jq -r "$od"
  log "Public IPv4 address"
  $P --service-code AmazonVPC --filters "$R" Type=TERM_MATCH,Field=group,Value=VPCPublicIPv4Address | jq -r "$od"
  # Flex instances are not burstable (no CPU-credit charges), unlike t3.
}

stage_budget() {
  local account; account=$(aws sts get-caller-identity --query Account --output text)
  if aws budgets describe-budget --account-id "$account" --budget-name "$BUDGET_NAME" >/dev/null 2>&1; then
    log "Budget $BUDGET_NAME already exists"; return
  fi
  : "${BUDGET_EMAIL:?set BUDGET_EMAIL in .env}"
  local tmp; tmp=$(mktemp -d)
  # IncludeCredit=false: alert on real spend, not spend minus the $120 credit.
  cat > "$tmp/budget.json" <<EOF
{"BudgetName": "$BUDGET_NAME", "BudgetLimit": {"Amount": "100", "Unit": "USD"},
 "TimeUnit": "MONTHLY", "BudgetType": "COST",
 "CostTypes": {"IncludeCredit": false, "IncludeRefund": false}}
EOF
  jq -n --arg email "$BUDGET_EMAIL" '[40, 70, 100] | map({
      Notification: {NotificationType: "ACTUAL", ComparisonOperator: "GREATER_THAN",
                     Threshold: ., ThresholdType: "ABSOLUTE_VALUE"},
      Subscribers: [{SubscriptionType: "EMAIL", Address: $email}]})' > "$tmp/notify.json"
  log "Creating budget with email alerts at \$40 / \$70 / \$100"
  run aws budgets create-budget --account-id "$account" --budget "file://$tmp/budget.json" \
    --notifications-with-subscribers "file://$tmp/notify.json" \
    --resource-tags "Key=$PROJECT_TAG_KEY,Value=$PROJECT_TAG_VALUE" >/dev/null
  rm -rf "$tmp"
}

stage_network() {
  local vpc sg myip
  vpc=$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true --query 'Vpcs[0].VpcId' --output text)
  [[ "$vpc" == vpc-* ]] || die "no default VPC in $AWS_DEFAULT_REGION"
  state_set VPC_ID "$vpc"

  log "Key pair $KEY_NAME"
  if aws ec2 describe-key-pairs --key-names "$KEY_NAME" >/dev/null 2>&1; then
    [[ -f "$KEY_FILE" ]] || die "key pair exists in AWS but $KEY_FILE is missing"
    echo "  exists"
  elif [[ "${DRY_RUN:-0}" == 1 ]]; then
    echo "+ aws ec2 create-key-pair --key-name $KEY_NAME --key-type ed25519 ... > $KEY_FILE" >&2
  else
    mkdir -p "$(dirname "$KEY_FILE")"
    run aws ec2 create-key-pair --key-name "$KEY_NAME" --key-type ed25519 \
      --tag-specifications "$(tag_spec key-pair)" --query KeyMaterial --output text > "$KEY_FILE"
    chmod 600 "$KEY_FILE"
  fi

  log "Security group $SG_NAME"
  sg=$(aws ec2 describe-security-groups --filters Name=group-name,Values="$SG_NAME" Name=vpc-id,Values="$vpc" \
       --query 'SecurityGroups[0].GroupId' --output text)
  if [[ "$sg" != sg-* ]]; then
    sg=$(run aws ec2 create-security-group --group-name "$SG_NAME" --vpc-id "$vpc" \
         --description "capstone k3s cluster" --tag-specifications "$(tag_spec security-group "$SG_NAME")" \
         --query GroupId --output text)
    # Nodes in the group may talk to each other on any port (k3s API, flannel VXLAN, kubelet).
    run aws ec2 authorize-security-group-ingress --group-id "$sg" \
      --ip-permissions "IpProtocol=-1,UserIdGroupPairs=[{GroupId=$sg,Description=cluster-internal}]" >/dev/null
  fi
  state_set SG_ID "$sg"

  # Re-runnable: drop rules for any old IP, then make sure my current IP has 22, 6443, 30000-32767.
  # Default: exactly my IP (/32). With --range24: my whole /24 (e.g. 49.36.32.0/24), for an
  # ISP that changes the last number often. Wider = less safe: anyone in that /24 can connect.
  # --add: keep every range already allowed (e.g. home + mobile hotspot) and only add mine.
  local ip range24=false add=false
  for opt in "$@"; do
    case "$opt" in
      --range24) range24=true ;;
      --add) add=true ;;
      *) die "unknown network option '$opt' (use --range24 and/or --add)" ;;
    esac
  done
  ip=$(curl -s https://checkip.amazonaws.com)
  [[ "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "could not read my public IP (got '$ip')"
  if $range24; then myip="${ip%.*}.0/24"; else myip="$ip/32"; fi
  if $add; then log "Adding $myip (my IP is $ip); keeping the ranges already allowed"
  else log "Allowing only $myip (my IP is $ip)"; fi
  local exists=false rules=""; [[ "$sg" == sg-* ]] && exists=true   # false only in a dry run
  $exists && ! $add && rules=$(aws ec2 describe-security-group-rules --filters Name=group-id,Values="$sg" \
    --query "SecurityGroupRules[?!IsEgress && CidrIpv4!=null && CidrIpv4!='$myip'].SecurityGroupRuleId" --output text)
  for rid in $rules; do
    [[ "$rid" == sgr-* ]] && run aws ec2 revoke-security-group-ingress --group-id "$sg" --security-group-rule-ids "$rid" >/dev/null
  done
  for range in 22:22 6443:6443 30000:32767; do
    local from=${range%:*} to=${range#*:} count=0
    $exists && count=$(aws ec2 describe-security-group-rules --filters Name=group-id,Values="$sg" \
      --query "length(SecurityGroupRules[?!IsEgress && CidrIpv4=='$myip' && FromPort==\`$from\`])" --output text)
    if [[ "$count" == 0 ]]; then
      run aws ec2 authorize-security-group-ingress --group-id "$sg" --tag-specifications "$(tag_spec security-group-rule)" \
        --ip-permissions "IpProtocol=tcp,FromPort=$from,ToPort=$to,IpRanges=[{CidrIp=$myip,Description=my-ip}]" >/dev/null
    fi
  done
  $exists && aws ec2 describe-security-group-rules --filters Name=group-id,Values="$sg" --output table \
    --query "SecurityGroupRules[?!IsEgress].{From:FromPort,To:ToPort,Cidr:CidrIpv4,Group:ReferencedGroupInfo.GroupId}"
  return 0
}

stage_iam() {
  local tmp; tmp=$(mktemp -d)
  cat > "$tmp/trust.json" <<'EOF'
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow",
  "Principal": {"Service": "ec2.amazonaws.com"}, "Action": "sts:AssumeRole"}]}
EOF
  # Least privilege for the manager when it runs on the server (Day 9).
  cat > "$tmp/policy.json" <<EOF
{"Version": "2012-10-17", "Statement": [
  {"Sid": "AsgRead", "Effect": "Allow", "Action": "autoscaling:Describe*", "Resource": "*"},
  {"Sid": "AsgScaleCapstoneOnly", "Effect": "Allow",
   "Action": ["autoscaling:SetDesiredCapacity", "autoscaling:TerminateInstanceInAutoScalingGroup"],
   "Resource": "*", "Condition": {"StringEquals": {"autoscaling:ResourceTag/project": "capstone"}}},
  {"Sid": "Ec2Read", "Effect": "Allow", "Action": "ec2:Describe*", "Resource": "*"},
  {"Sid": "CloudWatchRead", "Effect": "Allow",
   "Action": ["cloudwatch:GetMetricData", "cloudwatch:GetMetricStatistics", "cloudwatch:ListMetrics"], "Resource": "*"},
  {"Sid": "Pricing", "Effect": "Allow",
   "Action": ["pricing:GetProducts", "pricing:DescribeServices", "pricing:GetAttributeValues"], "Resource": "*"},
  {"Sid": "S3SecurityChecks", "Effect": "Allow",
   "Action": ["s3:ListAllMyBuckets", "s3:GetAccountPublicAccessBlock", "s3:GetBucketPublicAccessBlock",
              "s3:GetBucketPolicyStatus", "s3:GetBucketPolicy", "s3:GetBucketAcl", "s3:GetBucketLocation"],
   "Resource": "*"},
  {"Sid": "AuditBucketList", "Effect": "Allow", "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::$BUCKET"},
  {"Sid": "AuditBucketObjects", "Effect": "Allow", "Action": ["s3:PutObject", "s3:GetObject"],
   "Resource": "arn:aws:s3:::$BUCKET/*"},
  {"Sid": "IamRead", "Effect": "Allow", "Action": ["iam:Get*", "iam:List*"], "Resource": "*"}
]}
EOF
  log "Role $ROLE_NAME"
  if aws iam get-role --role-name "$ROLE_NAME" >/dev/null 2>&1; then echo "  exists"; else
    run aws iam create-role --role-name "$ROLE_NAME" --assume-role-policy-document "file://$tmp/trust.json" \
      --tags "Key=$PROJECT_TAG_KEY,Value=$PROJECT_TAG_VALUE" >/dev/null
  fi
  log "Inline policy capstone-ec2-policy (always refreshed)"
  run aws iam put-role-policy --role-name "$ROLE_NAME" --policy-name capstone-ec2-policy \
    --policy-document "file://$tmp/policy.json"
  log "Instance profile $ROLE_NAME"
  if aws iam get-instance-profile --instance-profile-name "$ROLE_NAME" >/dev/null 2>&1; then echo "  exists"; else
    run aws iam create-instance-profile --instance-profile-name "$ROLE_NAME" \
      --tags "Key=$PROJECT_TAG_KEY,Value=$PROJECT_TAG_VALUE" >/dev/null
    run aws iam add-role-to-instance-profile --instance-profile-name "$ROLE_NAME" --role-name "$ROLE_NAME"
    echo "  waiting 15 s for IAM to propagate"; [[ "${DRY_RUN:-0}" == 1 ]] || sleep 15
  fi
  rm -rf "$tmp"
}

stage_server() {
  need SG_ID network
  local iid eip alloc ami
  iid=$(aws ec2 describe-instances --filters Name=tag:Name,Values=capstone-server \
        Name=instance-state-name,Values=pending,running,stopping,stopped --query 'Reservations[0].Instances[0].InstanceId' --output text)
  if [[ "$iid" == i-* ]]; then log "Server $iid already exists"; state_set SERVER_ID "$iid"; return; fi

  log "Elastic IP"
  alloc=$(state_get EIP_ALLOC)
  if [[ -z "$alloc" ]]; then
    alloc=$(run aws ec2 allocate-address --domain vpc --tag-specifications "$(tag_spec elastic-ip capstone-server)" \
            --query AllocationId --output text)
    state_set EIP_ALLOC "$alloc"
  fi
  eip=$(aws ec2 describe-addresses --allocation-ids "$alloc" --query 'Addresses[0].PublicIp' --output text 2>/dev/null || echo DRYRUN)
  state_set EIP "$eip"

  ami=$(aws ssm get-parameter --name "$UBUNTU_AMI_PARAM" --query Parameter.Value --output text)
  state_set AMI_ID "$ami"
  local userdata; userdata=$(mktemp)
  cat > "$userdata" <<EOF
#!/bin/bash
set -eux
curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION='$K3S_VERSION' sh -s - server \\
  --tls-san $eip --write-kubeconfig-mode 600 --disable traefik --disable servicelb \\
  --node-label capstone/role=server
EOF
  log "Launching $SERVER_TYPE server ($ami, k3s $K3S_VERSION)"
  iid=$(run aws ec2 run-instances --image-id "$ami" --instance-type "$SERVER_TYPE" --key-name "$KEY_NAME" \
        --security-group-ids "$(state_get SG_ID)" --iam-instance-profile "Name=$ROLE_NAME" \
        --user-data "file://$userdata" --metadata-options HttpTokens=required,HttpEndpoint=enabled \
        --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=30,VolumeType=gp3,DeleteOnTermination=true}' \
        --tag-specifications "$(tag_spec instance capstone-server)" "$(tag_spec volume capstone-server)" \
        --query 'Instances[0].InstanceId' --output text)
  rm -f "$userdata"
  state_set SERVER_ID "$iid"
  [[ "${DRY_RUN:-0}" == 1 ]] && return
  aws ec2 wait instance-running --instance-ids "$iid"
  run aws ec2 associate-address --allocation-id "$alloc" --instance-id "$iid" >/dev/null
  state_set SERVER_PRIVATE_IP "$(aws ec2 describe-instances --instance-ids "$iid" \
    --query 'Reservations[0].Instances[0].PrivateIpAddress' --output text)"
  log "Waiting for SSH and k3s (2-4 minutes)"
  for _ in $(seq 1 40); do
    ssh_server 'sudo k3s kubectl get nodes' 2>/dev/null && { echo "server $iid ready at $eip"; return; }
    sleep 10
  done
  die "k3s not ready after ~7 min; check: ssh -i $KEY_FILE ubuntu@$eip 'sudo cat /var/log/cloud-init-output.log'"
}

stage_kubeconfig() {
  need EIP server
  mkdir -p ~/.kube
  [[ -f ~/.kube/config ]] && cp ~/.kube/config ~/.kube/config.bak
  ssh_server 'sudo cat /etc/rancher/k3s/k3s.yaml' | sed "s/127.0.0.1/$(state_get EIP)/" > ~/.kube/config
  chmod 600 ~/.kube/config
  log "kubectl now points at the k3s server"; kubectl get nodes -o wide
}

stage_monitoring() {
  helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null 2>&1 || true
  helm repo update prometheus-community >/dev/null
  # Download the chart once (with retries) and install from the local file:
  # the GitHub release download sometimes times out.
  local cache="$HOME/.cache/capstone-charts" chart
  chart="$cache/kube-prometheus-stack-$CHART_VERSION.tgz"
  mkdir -p "$cache"
  for i in 1 2 3 4; do
    [[ -f "$chart" ]] && break
    timeout 120 helm pull prometheus-community/kube-prometheus-stack --version "$CHART_VERSION" -d "$cache" \
      || { echo "  chart download failed (try $i), retrying"; sleep 10; }
  done
  [[ -f "$chart" ]] || die "could not download kube-prometheus-stack $CHART_VERSION"
  local pw; pw=$(state_get GRAFANA_PASSWORD)
  [[ -n "$pw" ]] || { pw=$(openssl rand -hex 12); state_set GRAFANA_PASSWORD "$pw"; }
  local secret; secret=$(mktemp); chmod 600 "$secret"
  echo "grafana: {adminPassword: \"$pw\"}" > "$secret"   # kept out of the printed command
  log "Installing kube-prometheus-stack $CHART_VERSION (5-10 minutes)"
  run helm upgrade --install mon "$chart" \
    --namespace monitoring --create-namespace -f monitoring-values.yaml -f "$secret" --wait --timeout 15m
  rm -f "$secret"
  kubectl -n monitoring get pods,pvc
  echo "Grafana: kubectl -n monitoring port-forward svc/mon-grafana 3000:80  (user admin, password in .state)"
}

stage_workers() {
  need SERVER_PRIVATE_IP server
  local token data lt_exists subnets
  token=$(ssh_server 'sudo cat /var/lib/rancher/k3s/server/node-token')   # never printed
  [[ -n "$token" ]] || die "could not read k3s token from server"
  data=$(mktemp); chmod 600 "$data"
  # Known limitation (see report): the token is stored in the launch template user-data.
  local userdata; userdata=$(cat <<EOF | base64 -w0
#!/bin/bash
set -eux
T=\$(curl -s -X PUT http://169.254.169.254/latest/api/token -H 'X-aws-ec2-metadata-token-ttl-seconds: 300')
IID=\$(curl -s -H "X-aws-ec2-metadata-token: \$T" http://169.254.169.254/latest/meta-data/instance-id)
curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION='$K3S_VERSION' K3S_URL='https://$(state_get SERVER_PRIVATE_IP):6443' \\
  K3S_TOKEN='$token' sh -s - agent --node-name "\$IID" --node-label capstone/role=worker
EOF
)
  jq -n --arg ami "$(state_get AMI_ID)" --arg key "$KEY_NAME" --arg sg "$(state_get SG_ID)" --arg ud "$userdata" \
        --arg type "$WORKER_TYPE" '{
    ImageId: $ami, InstanceType: $type, KeyName: $key, SecurityGroupIds: [$sg], UserData: $ud,
    MetadataOptions: {HttpTokens: "required", HttpEndpoint: "enabled"},
    BlockDeviceMappings: [{DeviceName: "/dev/sda1", Ebs: {VolumeSize: 20, VolumeType: "gp3", DeleteOnTermination: true}}],
    TagSpecifications: (["instance", "volume"] | map({ResourceType: ., Tags: [
      {Key: "project", Value: "capstone"}, {Key: "Name", Value: "capstone-worker"}]}))}' > "$data"

  if aws ec2 describe-launch-templates --launch-template-names "$LT_NAME" >/dev/null 2>&1; then
    log "Launch template $LT_NAME exists: adding a new version and making it default"
    local v; v=$(run aws ec2 create-launch-template-version --launch-template-name "$LT_NAME" \
      --launch-template-data "file://$data" --query LaunchTemplateVersion.VersionNumber --output text)
    run aws ec2 modify-launch-template --launch-template-name "$LT_NAME" --default-version "$v" >/dev/null
  else
    log "Creating launch template $LT_NAME ($WORKER_TYPE, joins k3s $K3S_VERSION)"
    run aws ec2 create-launch-template --launch-template-name "$LT_NAME" --launch-template-data "file://$data" \
      --tag-specifications "$(tag_spec launch-template)" >/dev/null
  fi
  rm -f "$data"

  # Workers live in the server's subnet/AZ only: web sends ~29 KB per request and traffic
  # between AZs costs $0.010/GB each way (overload1: 37 GB). teardown deletes the ASG.
  subnets=$(aws ec2 describe-instances --instance-ids "$(state_get SERVER_ID)" \
            --query 'Reservations[0].Instances[0].SubnetId' --output text)
  if [[ $(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names "$ASG_NAME" \
          --query 'length(AutoScalingGroups)' --output text) == 1 ]]; then
    log "ASG $ASG_NAME already exists (uses the default launch template version)"
    current=$(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names "$ASG_NAME" \
              --query 'AutoScalingGroups[0].VPCZoneIdentifier' --output text)
    if [[ "$current" != "$subnets" ]]; then
      log "Pinning ASG to the server's subnet $subnets (was $current)"
      run aws autoscaling update-auto-scaling-group --auto-scaling-group-name "$ASG_NAME" \
        --vpc-zone-identifier "$subnets"
    fi
  else
    log "Creating ASG $ASG_NAME (min 0 / max 2 / desired 0) in the server's subnet $subnets"
    run aws autoscaling create-auto-scaling-group --auto-scaling-group-name "$ASG_NAME" \
      --launch-template "LaunchTemplateName=$LT_NAME,Version=\$Default" \
      --min-size 0 --max-size 2 --desired-capacity 0 --vpc-zone-identifier "$subnets" \
      --tags "ResourceId=$ASG_NAME,ResourceType=auto-scaling-group,Key=$PROJECT_TAG_KEY,Value=$PROJECT_TAG_VALUE,PropagateAtLaunch=true"
  fi
}

stage_s3() {
  log "Audit bucket $BUCKET"
  if aws s3api head-bucket --bucket "$BUCKET" 2>/dev/null; then echo "  exists"; else
    run aws s3api create-bucket --bucket "$BUCKET" \
      --create-bucket-configuration "LocationConstraint=$AWS_DEFAULT_REGION" >/dev/null
  fi
  run aws s3api put-public-access-block --bucket "$BUCKET" --public-access-block-configuration \
    BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
  run aws s3api put-bucket-tagging --bucket "$BUCKET" \
    --tagging "TagSet=[{Key=$PROJECT_TAG_KEY,Value=$PROJECT_TAG_VALUE}]"
  state_set BUCKET "$BUCKET"
}

stage_app() {
  need EIP server
  # The namespace must exist before the server can validate the objects inside it.
  kubectl get namespace demo >/dev/null 2>&1 || run kubectl create namespace demo --save-config
  log "Validating web.yaml against the cluster"
  kubectl apply --dry-run=server -f web.yaml
  run kubectl apply -f web.yaml
  kubectl -n demo rollout status deploy/web --timeout=180s
  kubectl -n demo get pods -o wide
  log "App URL: $(app_url)"; curl -s "$(app_url)/"; echo
}

stage_status() {
  cat "$STATE_FILE" 2>/dev/null | grep -v PASSWORD || echo "(no .state yet)"
  local iid; iid=$(state_get SERVER_ID)
  [[ -n "$iid" ]] && aws ec2 describe-instances --instance-ids "$iid" --output text \
    --query 'Reservations[0].Instances[0].[InstanceId,InstanceType,State.Name]'
  aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names "$ASG_NAME" --output text \
    --query 'AutoScalingGroups[0].[AutoScalingGroupName,MinSize,MaxSize,DesiredCapacity,length(Instances)]' 2>/dev/null || true
  kubectl get nodes 2>/dev/null || echo "(cluster not reachable)"
}

stage_stop() {  # save money while idle; EIP stays attached (still billed per hour as public IPv4)
  need SERVER_ID server
  if [[ $(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names "$ASG_NAME" \
          --query 'length(AutoScalingGroups)' --output text) == 1 ]]; then
    run aws autoscaling update-auto-scaling-group --auto-scaling-group-name "$ASG_NAME" --desired-capacity 0
    kubectl delete node -l capstone/role=worker --ignore-not-found 2>/dev/null || true
  fi
  run aws ec2 stop-instances --instance-ids "$(state_get SERVER_ID)" >/dev/null
  [[ "${DRY_RUN:-0}" == 1 ]] || aws ec2 wait instance-stopped --instance-ids "$(state_get SERVER_ID)"
  echo "stopped"
}

stage_start() {
  need SERVER_ID server
  run aws ec2 start-instances --instance-ids "$(state_get SERVER_ID)" >/dev/null
  [[ "${DRY_RUN:-0}" == 1 ]] && return
  aws ec2 wait instance-running --instance-ids "$(state_get SERVER_ID)"
  log "Waiting for the Kubernetes API"
  for _ in $(seq 1 30); do kubectl get --raw /readyz >/dev/null 2>&1 && { kubectl get nodes; return; }; sleep 10; done
  die "API not ready after 5 min"
}

case "${1:-}" in
  prices|budget|network|iam|server|kubeconfig|monitoring|workers|s3|app|status|stop|start) "stage_$1" "${@:2}" ;;
  *) sed -n '2,7p' "$0"; exit 1 ;;
esac
