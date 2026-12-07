#!/bin/bash
# Same framework poller/rendering/dedup/transport as the life agent, constrained at entry.
set -euo pipefail
AGENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# Check each poll: a later framework/kit downgrade must not silently widen it.
python3 "$AGENT_DIR/routines/bundle/health-reminder-ctl.py" check
export LIFEKIT_INSTANCE_ROOT="$AGENT_DIR"
exec /bin/bash "$AGENT_DIR/routines/remind.sh" --owner health "$@"
