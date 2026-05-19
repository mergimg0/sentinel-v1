#!/usr/bin/env bash
# GRPO Heartbeat Monitor — shows real-time learning status
# Usage: ./grpo_heartbeat.sh [project-id]
# shellcheck source=lib/env.sh
source "$(dirname "$0")/lib/env.sh"
PROJECT="${1:-proofforge-079c4a}"
TRAJ="$STATE_DIR/projects/$PROJECT/grpo/trajectories.jsonl"

echo "=== GRPO HEARTBEAT — $PROJECT ==="
echo "Watching: $TRAJ"
echo ""

if [ ! -f "$TRAJ" ]; then
    echo "ERROR: No trajectory file found"
    exit 1
fi

# Last 12 entries (2 full GRPO cycles × 6 modes)
echo "--- Latest Evaluator Scores ---"
tail -12 "$TRAJ" | python3 -c "
import sys, json
scores = {}
for line in sys.stdin:
    try:
        e = json.loads(line)
        mode = e.get('mode', '?')
        ev = e.get('evaluator', 0)
        scores[mode] = ev
    except: pass
flat_count = sum(1 for s in scores.values() if abs(s - 0.5025) < 0.001)
for m, s in sorted(scores.items()):
    marker = '⚡' if abs(s - 0.5025) > 0.001 else '💤'
    print(f'  {marker} {m:20s} eval={s:.6f}')
print()
if flat_count == len(scores):
    print('STATUS: 💤 ALL FLAT (0.5025) — GRPO not learning yet')
elif flat_count > 0:
    print(f'STATUS: 🔄 PARTIAL — {len(scores)-flat_count}/{len(scores)} modes showing gradient')
else:
    print('STATUS: ⚡ ALL MODES LEARNING — gradient detected across all modes')
"

echo ""
echo "--- Weight Changes (last 6 iterations) ---"
tail -36 "$TRAJ" | python3 -c "
import sys, json
changes = {}
for line in sys.stdin:
    try:
        e = json.loads(line)
        mode = e.get('mode', '?')
        changed = e.get('weights_changed', False)
        if mode not in changes:
            changes[mode] = []
        changes[mode].append('✓' if changed else '·')
    except: pass
for m, c in sorted(changes.items()):
    print(f'  {m:20s} [{\" \".join(c[-6:])}]')
"

echo ""
echo "--- SOS State ---"
for mode in prompt_forge orange_team insight_miner arch_sentinel token_economist idea_reactor; do
    python3 -c "
import json
try:
    d = json.load(open('$STATE_DIR/modes/${mode}/sos_state.json'))
    top_k = sorted(d['weights'].items(), key=lambda x: -x[1])[:2]
    bot = sorted(d['weights'].items(), key=lambda x: x[1])[:1]
    print(f'  {\"$mode\":20s} iter={d[\"iteration\"]:3d} gap={d[\"convergence_gap\"]:.4f} top={top_k[0][0]}={top_k[0][1]:.3f} bot={bot[0][0]}={bot[0][1]:.3f}')
except: print(f'  {\"$mode\":20s} no state')
" 2>/dev/null
done
