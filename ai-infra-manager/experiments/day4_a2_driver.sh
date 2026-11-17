#!/usr/bin/env bash
# Scenario a2 (2026-11-18): the Day 4 scenario-a ramp again, with Locust reconnecting every 20
# requests and the asymmetric cooldowns. Same ramp as run 1: 40 -> 520 users in 16 min, then 50.
# Runs detached: setsid nohup ./experiments/day4_a2_driver.sh > /tmp/a2.log 2>&1 &
cd "$(dirname "$0")/.."
./experiments/day4_live.sh event a2 "scenario a2: ramp 40->520 users 16 min, then 50 users; RECONNECT_EVERY=20"
./experiments/day4_live.sh loop a2 26
./experiments/day4_live.sh locust ramp 40 520 16
sleep $((16 * 60 + 30))
./experiments/day4_live.sh locust steady 50 50 30
