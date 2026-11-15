#!/usr/bin/env bash
# Local Docker test of target-app v1.1: blocklist (403, expiry, reload, bad/missing file), /health
# and /metrics never blocked. Run from WSL after ./build.sh --no-push v1.1.
set -u
D=$(mktemp -d); chmod 755 $D
future=$(date -u -d '+10 min' +%Y-%m-%dT%H:%M:%S+00:00); past=$(date -u -d '-1 min' +%Y-%m-%dT%H:%M:%S+00:00)
echo "{\"entries\": {\"198.51.100.77\": \"$future\", \"198.51.100.88\": \"$past\"}}" > $D/blocked.json; chmod 644 $D/blocked.json
docker rm -f w11 w1 >/dev/null 2>&1
docker run -d --name w11 --cpus 0.5 -p 18011:8000 -v $D:/etc/blocklist:ro shrinivas02/web:v1.1 >/dev/null
docker run -d --name w1  --cpus 0.5 -p 18001:8000 shrinivas02/web:v1 >/dev/null
sleep 4
c() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
pass=0; fail=0; t() { if [ "$2" = "$3" ]; then echo "ok   $1 ($2)"; pass=$((pass+1)); else echo "FAIL $1 (got $2, want $3)"; fail=$((fail+1)); fi; }
U=http://localhost:18011
t "version"                    "$(curl -s $U/ | grep -o '"version":"[^"]*"')" '"version":"v1.1"'
t "blocked ip -> 403"          "$(c -H 'X-Forwarded-For: 198.51.100.77' $U/work?ms=1)" 403
t "blocked ip login -> 403"    "$(c -X POST -H 'content-type: application/json' -H 'X-Forwarded-For: 198.51.100.77' -d '{"username":"alice","password":"x"}' $U/login)" 403
t "other ip -> 200"            "$(c -H 'X-Forwarded-For: 203.0.113.5' $U/work?ms=1)" 200
t "expired entry -> 200"       "$(c -H 'X-Forwarded-For: 198.51.100.88' $U/work?ms=1)" 200
t "health never blocked"       "$(c -H 'X-Forwarded-For: 198.51.100.77' $U/health)" 200
t "metrics never blocked"      "$(c -H 'X-Forwarded-For: 198.51.100.77' $U/metrics)" 200
t "blocked counter exported"   "$(curl -s $U/metrics | grep -c '^blocked_requests_total{source_ip="198.51.100.77"} 2.0')" 1
echo '{"entries": {}}' > $D/blocked.json; sleep 6
t "reload: unblocked after 6s" "$(c -H 'X-Forwarded-For: 198.51.100.77' $U/work?ms=1)" 200
echo "{\"entries\": {\"198.51.100.77\": \"$future\"}}" > $D/blocked.json; sleep 6
t "re-blocked after reload"    "$(c -H 'X-Forwarded-For: 198.51.100.77' $U/work?ms=1)" 403
echo 'not json' > $D/blocked.json; sleep 6
t "bad file keeps last list"   "$(c -H 'X-Forwarded-For: 198.51.100.77' $U/work?ms=1)" 403
rm $D/blocked.json; sleep 6
t "missing file -> 200"        "$(c -H 'X-Forwarded-For: 198.51.100.77' $U/work?ms=1)" 200
docker rm -f w11 w1 >/dev/null; rm -rf $D
echo "passed=$pass failed=$fail"
