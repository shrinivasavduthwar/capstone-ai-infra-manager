# Next steps

## Sunday: worker IAM role (needed before the in-cluster pilot)

**Found 2026-11-20 (plan b test):** the worker launch template `capstone-worker-lt` has **no IAM instance
profile**; only the server has `capstone-ec2-role`. So pods on workers get no AWS credentials, whatever the IMDS
hop limit (version 2 set hop limit 2; that was needed but is not enough). Effects today:
- the in-cluster agent loop, when it runs on the load-generator worker (its preferred place during experiments),
  cannot read the ASG / EC2 / pricing / posture and **cannot scale nodes** (core.actions needs the ASG API);
- the plan (b) driver therefore runs on the server (the only node with the role).

**For the pilot the loop must be able to scale nodes.** Options (decide Sunday; both are AWS changes to show first):
1. Add `IamInstanceProfile: capstone-ec2-role` to a new launch template version (the role already has exactly the
   permissions the loop uses; workers would get the same rights as the server). Simplest.
2. A separate, narrower worker role (read-only + nothing else) and keep the loop pinned to the server.
3. No AWS change: pin the loop to the server (`nodeSelector` control-plane); it then shares the server's 2 vCPU
   with web during experiments (affects measured capacity slightly).
Then re-run `scripts/manager_check.sh` with the loop on a worker and confirm a node add works from the cluster.
