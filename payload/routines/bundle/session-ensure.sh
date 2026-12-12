#!/bin/bash
# session-ensure.sh -- idempotent "ensure today's health-session task exists".
#
# Called when the owner commits to / starts a workout session (S2). Guarantees
# exactly one OPEN session task for the day. Sequence uses "헬스" until close;
# weekday uses "헬스 - <split>" in advance. Both settle actual times at close.
# Reconcile-before-write: never creates a dup.
#
# Usage:
#   session-ensure.sh [YYYY-MM-DD] [split_code] [HH:MM] [minutes]
#     date defaults to today (KST); split_code optional (else planned next split).
#
# SESSION BIRTH (2026-08-26). This script is also the CODE CARRIER for
# `files/program/session-open`. Until now session-open had ZERO code callers:
# the instruction to run it lived only in workout-session/SKILL.md prose
# (~L91, L816-822, L1309-1316, L1664), and prose is not a caller. The measured
# cost is on disk -- sessions 10090 (08-22), 10091 (08-24) and 10092 (08-25)
# have NO "헬스" timeblock at all, because neither this gate nor session-open
# was ever actually run on those days. `routines/session-gate.py` is a test
# harness, not a caller.
#
# Same discipline session-closeout already applies with close_day_timeblock:
# "CODE decides, not the model". The session task and the session ROW are one
# event, so they get one carrier. session-open is idempotent (re-running it on
# the same day returns the existing session, never duplicates or clobbers a
# tag) and best-effort, so driving it here cannot make this gate worse.
#
# ORDERING: session-open runs FIRST, before the kit_life task gate. A missing
# task CLI must not be able to suppress the session ROW -- the row is the thing
# every set-add later hangs off, the task is calendar bookkeeping.
#
# RE-ENTRANCY: WARG_SESSION_OPEN_CHAIN is the chain flag for this pair, read by
# the same `set means someone else owns this edge` rule as
# LIFEKIT_SESSION_CLOSE_CHAIN. Set it before calling this script from anything
# that session-open itself drives. Asserted in
# tests/test-session-lifecycle-wiring.py (the close-chain flag went unasserted
# for a day and that is how this class of defect survives).
#
# INSTALL COMPLETION RUNS FIRST (2026-09-14). Before session birth, this gate
# drives routines/bundle/health-install-ensure.sh -- the pack's install-
# completion lane, which seeds the health taxonomy if it has not been seeded.
# It is here because a kind=pack install has no post-install execution hook at
# all (measured; see that script's header), so the earliest code this pack owns
# on a fresh instance is the gate the owner's first "운동 시작" already reaches.
# Ordering is load-bearing: session-open READS the taxonomy to decide whether to
# print its install-incomplete banner, so seeding after it would leave the first
# session of an instance's life reporting a gap that had just been closed.
# The banner is NOT replaced -- it is the backstop for every path that does not
# come through here.
#
# stdout:
#   FREE<TAB><session_id>          a free session is open: the ONLY line, nothing
#                                  else ran (no session-open, no task, no sweep)
#   TAXONOMY<TAB>...               install-completion lane (first line; see
#                                  health-install-ensure.sh for the shapes)
#   OPENED<TAB><session_id>        session row opened/confirmed (first line,
#                                  omitted when session-open is unavailable,
#                                  skipped by the chain flag, or fails)
#   EXISTS<TAB><id><TAB><title>    an open session task already exists for DAY
#   CREATED<TAB><id><TAB><title>   a new session task was created
#   NONE                           CLI unavailable / could not proceed (graceful)
#
# Exit codes: 0 always on the happy/graceful paths.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# The framework's durable replacement intent closes this legacy birth seat.
if [[ -e "$SCRIPT_DIR/../../config/packs/pack_health.replacement.json" || -L "$SCRIPT_DIR/../../config/packs/pack_health.replacement.json" ]]; then
  echo 'LEGACY_RETIRED: pack_health replacement admission is closed' >&2
  exit 2
fi

# Resolve kit_life.sh: prefer $PROJECT_ROOT, else walk up from this script.
# PACKED 2026-09-12: this file used to live at <instance>/routines/ (one level
# below the root). As a pack-owned bundle routine it installs to
# <instance>/routines/bundle/, i.e. TWO levels down -- the old single `..`
# would resolve ROOT to <instance>/routines and every path below would miss.
# Probe instead of counting levels, so the script survives either home.
if [[ -n "${PROJECT_ROOT:-}" && -x "$PROJECT_ROOT/database/kit_life.sh" ]]; then
  ROOT="$PROJECT_ROOT"
else
  ROOT=""
  for _up in ".." "../.."; do
    _cand="$(cd "$SCRIPT_DIR/$_up" && pwd)"
    if [[ -d "$_cand/database" && -d "$_cand/service" ]]; then ROOT="$_cand"; break; fi
  done
  [[ -n "$ROOT" ]] || ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
fi
LIFEKIT="$ROOT/database/kit_life.sh"

DAY="${1:-$(TZ=Asia/Seoul date +%F)}"
SPLIT="${2:-}"
START_TIME="${3:-}"
DURATION_MIN="${4:-}"

# A later day is only ever PLANNED, never opened: no session row, no marker, no
# install lane before its date (a request that names tomorrow's workout must not open today).
TODAY_KST="$(TZ=Asia/Seoul date +%F)"
if [[ "$DAY" > "$TODAY_KST" && -z "${WARG_WORKOUT_PLAN_ONLY:-}" ]]; then
  export WARG_WORKOUT_PLAN_ONLY=1
  echo "FUTURE_DAY date=$DAY today=$TODAY_KST -- planned only, no session opened; the session opens on its day" >&2
fi

# ---- a FREE session is open: no-op (rehearsal S2, 2026-10-11) -------------
# The free open (`session-open --free`) is the whole open. With the marker on
# its free row, the session-open below would refuse to reconcile into it
# (force_new) and birth a SECOND, planned session plus a planned day block.
# Open = the marker names a free row the .session-closed tombstone does not.
STATE_DIR="${LIFEKIT_HEALTH_STATE_DIR:-$ROOT/files/program}"
# r14: bytecode cache outside the installed tree, so every python child of this
# gate compiles once instead of on every start (the caller may have turned
# bytecode writing off; that stays true for the installed tree itself).
export PYTHONPYCACHEPREFIX="$STATE_DIR/.pycache"
unset PYTHONDONTWRITEBYTECODE
FREE_SID=""
if [[ -f "$STATE_DIR/.active-session" && -f "$ROOT/database/kit_life.db" \
      && -f "$ROOT/service/health/free_session.py" ]]; then
  # Plain sqlite3 here, not `from free_session import is_free`: that import
  # chain costs ~0.6 s of the gate and this check must stay instant.
  FREE_SID="$(python3 - "$ROOT/database/kit_life.db" "$STATE_DIR" <<'PY' 2>/dev/null || true
import os, sqlite3, sys
def _id(name):
    try:
        with open(os.path.join(sys.argv[2], name)) as fh:
            txt = fh.read().strip()
        return int(txt) if txt else None
    except (OSError, ValueError):
        return None
sid = _id(".active-session")
if sid is not None and sid != _id(".session-closed"):
    try:
        with sqlite3.connect('file:%s?mode=ro' % os.path.abspath(sys.argv[1]), uri=True) as cx:
            row = cx.execute('SELECT st.code FROM workouts w JOIN session_type st '
                             'ON st.id=w.session_type_id WHERE w.id=?', (sid,)).fetchone()
        recover = False
        if row and row[0] == "\ubcf4\ucda9":
            # the extra-session recover row (its own prescription file)
            import hashlib, json
            key = hashlib.sha256(os.path.realpath(sys.argv[1]).encode()).hexdigest()[:16]
            with open(os.path.join(sys.argv[2], ".free-sessions", "%s-%s.json" % (key, sid))) as fh:
                recover = json.load(fh).get("extra_purpose") == "recover"
        if row and (row[0] == "\uc790\uc720" or recover):
            print(sid)
    except sqlite3.Error:
        pass
PY
)"
fi
# AHLT-145: a split named through session-start replaces a free session that
# holds nothing of the owner's (session-open discards it); else the no-op stands.
if [[ -n "$FREE_SID" && -n "${WARG_SESSION_ENSURE_RELAY:-}" && -n "$SPLIT" ]] \
   && python3 - "$ROOT/service/health" "$ROOT/database/kit_life.db" "$FREE_SID" "$STATE_DIR" <<'PY' 2>/dev/null
import sys
sys.path.insert(0, sys.argv[1])
from session_state import holds_input
sys.exit(1 if holds_input(*sys.argv[2:]) else 0)
PY
then
  FREE_SID=""
fi
if [[ -n "$FREE_SID" ]]; then
  printf 'FREE\t%s\n' "$FREE_SID"
  exit 0
fi

# Resolve an opted-in weekday before birth and before the occurrence title.
# Explicit owner split choices keep their existing precedence.
if [[ -z "$SPLIT" && -x "$ROOT/service/health/workout-plan" ]]; then
  SPLIT="$("$ROOT/service/health/workout-plan" --weekday-split "$DAY")"
fi

# ---- install completion: seed the taxonomy if it has not been seeded -------
# Never gates. The lane exits 0 on every path including its own failures, and
# `|| true` covers the one case it cannot (the file not being executable at all,
# e.g. a partial copy). A missing seed must not be able to suppress session
# birth -- session-open names the gap loudly and the session still opens.
INSTALL_ENSURE="$SCRIPT_DIR/health-install-ensure.sh"
if [[ -n "${WARG_WORKOUT_PLAN_ONLY:-}" ]]; then
  : # planning does not open a session or seed install state
elif [[ -n "${WARG_HEALTH_INSTALL_CHAIN:-}" ]]; then
  : # re-entrancy: something upstream already ran this lane in this chain
elif [[ -x "$INSTALL_ENSURE" ]]; then
  # r14: the lane costs ~1 s of every session start. A lane run that came back
  # completely silent (nothing unmet, nothing to tell) is stamped with the
  # signature of the files it depends on and is not repeated until one changes
  # or the taxonomy table is empty. A noisy run is never stamped.
  LANE_STAMP="$STATE_DIR/.install-lane-ok"
  H="$ROOT/service/health"
  LANE_SIG="$(stat -f '%z:%m' "$INSTALL_ENSURE" "$H/health_taxonomy_seed.py" "$H/health_taxonomy_seed.sql" \
      "$H/session_start_action.py" "$H/program_update.py" "$H/program_document_seed.py" \
      "$H/program-init" "$H/onboarding-gate" "$STATE_DIR/program.yaml" "$ROOT/.instance.conf" 2>/dev/null \
    || stat -c '%s:%Y' "$INSTALL_ENSURE" "$H/health_taxonomy_seed.py" "$H/health_taxonomy_seed.sql" \
      "$H/session_start_action.py" "$H/program_update.py" "$H/program_document_seed.py" \
      "$H/program-init" "$H/onboarding-gate" "$STATE_DIR/program.yaml" "$ROOT/.instance.conf" 2>/dev/null || true)"
  LANE_SIG="$(printf '%s' "$LANE_SIG" | tr '\n' ' ')"
  LANE_SKIP=""
  if [[ -n "$LANE_SIG" && -f "$LANE_STAMP" && "$(cat "$LANE_STAMP" 2>/dev/null)" == "$LANE_SIG" ]] \
     && python3 - "$ROOT/database/kit_life.db" <<'PYSEEDED' 2>/dev/null
import sqlite3, sys
with sqlite3.connect('file:%s?mode=ro' % sys.argv[1], uri=True) as cx:
    sys.exit(0 if cx.execute('SELECT 1 FROM ax_exercise LIMIT 1').fetchone() else 1)
PYSEEDED
  then
    LANE_SKIP=1
  fi
  if [[ -z "$LANE_SKIP" ]]; then
    LANE_ERR="$(mktemp 2>/dev/null || echo /dev/null)"
    LANE_RC=0
    LANE_OUT="$(WARG_HEALTH_INSTALL_CHAIN=1 "$INSTALL_ENSURE" --quiet 2>"$LANE_ERR")" || LANE_RC=$?
    [[ -z "$LANE_OUT" ]] || printf '%s\n' "$LANE_OUT"
    [[ ! -s "$LANE_ERR" ]] || cat "$LANE_ERR" >&2
    if [[ "$LANE_RC" -eq 0 && -z "$LANE_OUT" && ! -s "$LANE_ERR" && -n "$LANE_SIG" ]]; then
      printf '%s' "$LANE_SIG" > "$LANE_STAMP" 2>/dev/null || true
    fi
    [[ "$LANE_ERR" == /dev/null ]] || rm -f "$LANE_ERR"
  fi
else
  echo "session-ensure: health-install-ensure.sh not executable at $INSTALL_ENSURE" >&2
fi

# ---- session birth: drive session-open (idempotent, best-effort) ----------
# Never `set -e`-aborts this gate: a failed birth still leaves the task gate
# below to run, and the operator line goes to stderr where cron-guard sees it.
# PACKED 2026-09-12: was files/program/session-open -- a pre-pack location.
# The engine ships from this pack's payload/service/health/, so a freshly
# minted instance has it at service/health/session-open and nowhere else.
SESSION_OPEN="$ROOT/service/health/session-open"
if [[ -n "${WARG_WORKOUT_PLAN_ONLY:-}" ]]; then
  : # session birth belongs to the later start
elif [[ -n "${WARG_SESSION_OPEN_CHAIN:-}" ]]; then
  echo "session-ensure: session-open skipped -- WARG_SESSION_OPEN_CHAIN set" >&2
elif [[ -x "$SESSION_OPEN" ]]; then
  # STDERR IS NOT NOISE (2026-09-12). This used to carry `2>/dev/null`, which
  # discarded every operator diagnostic session-open emits on the headless
  # path -- including the taxonomy announcement it now makes at session birth
  # ("the pack_health seed never ran on this DB"). A gate whose whole job is to
  # be the CODE CARRIER for session-open must not be the thing that silences
  # it. Command substitution captures fd 1 only, so dropping the redirect is
  # all it takes: session-open's stderr flows to THIS script's stderr, where
  # cron-guard already looks, while stdout stays captured for session_id.
  SO_OUT=""
  SO_RC=0
  SO_ARGS=(--date "$DAY")
  # A stated plan owns today's split even on a supplementary/rest weekday.
  if [[ -z "$SPLIT" && -x "$ROOT/service/health/workout-plan" ]]; then
    SPLIT="$(python3 - "$ROOT/service/health" "$ROOT/database/kit_life.db" "$DAY" <<'PYPLAN'
import sqlite3, sys
sys.path.insert(0, sys.argv[1])
from workout_plan import planned
with sqlite3.connect(sys.argv[2]) as conn:
    row = planned(conn, sys.argv[3])
if row and row[2]:
    print(row[2])
PYPLAN
)"
  fi
  if [[ -n "$SPLIT" ]]; then SO_ARGS+=(--split "$SPLIT"); fi
  # The owner's answer to the extra-session question (session-open --extra).
  if [[ -n "${WARG_SESSION_EXTRA:-}" ]]; then SO_ARGS+=(--extra "$WARG_SESSION_EXTRA"); fi
  SO_OUT="$(WARG_SESSION_OPEN_CHAIN=1 "$SESSION_OPEN" "${SO_ARGS[@]}")" || SO_RC=$?
  # One-call start (service/health/session-start): relay session-open's own
  # stdout (CARE / START_CARD / NOTE lines) so the caller needs no second open.
  if [[ -n "${WARG_SESSION_ENSURE_RELAY:-}" && -n "$SO_OUT" ]]; then
    printf '%s\n' "$SO_OUT"
  fi
  if [[ "$SO_RC" -eq 0 ]]; then
    # session-open stdout: "OPENED session_id=<id> ..." -- re-emit the id in
    # this script's own TAB shape so one call carries both halves.
    # ONE awk, not `sed | head -1`: under `set -o pipefail` an early-closing
    # `head` can make the upstream stage exit 141 (SIGPIPE) and take the whole
    # assignment -- and with `set -e`, the script -- down. awk's own `exit`
    # after the first match has no second stage to race.
    SO_SID="$(printf '%s\n' "$SO_OUT" | awk '
      match($0, /session_id=[0-9]+/) {
        print substr($0, RSTART + 11, RLENGTH - 11); exit
      }')"
    if [[ -n "$SO_SID" ]]; then
      printf 'OPENED\t%s\n' "$SO_SID"
    else
      echo "session-ensure: session-open gave no session_id -- $SO_OUT" >&2
    fi
  else
    echo "session-ensure: session-open exit=$SO_RC (task gate continues)" >&2
  fi
else
  echo "session-ensure: session-open not executable at $SESSION_OPEN" >&2
fi

# ---- ghost-block sweep (2026-09-30) -----------------------------------------
# A block this gate opened for a session that then ended with NO sets (mock,
# diagnosis, walked away) is never settled by anything: a ghost in
# task-overdue. session-block archives exactly those -- blocks whose note links
# a session (`session-ensure sid=<id>`, written below) that has no sets and is
# from an earlier day or no longer exists. Today's and the active session's
# blocks are never touched. Best-effort, never gates.
SESSION_BLOCK="$ROOT/service/health/session-block"
sweep_ghost_blocks() {
  if [[ -z "${WARG_WORKOUT_PLAN_ONLY:-}" && -x "$SESSION_BLOCK" && -f "$ROOT/database/kit_life.db" ]]; then
    "$SESSION_BLOCK" sweep --db "$ROOT/database/kit_life.db" --today "$DAY" >&2 || true
  fi
}
# Rebind today's orphan first: sweeping before reconciliation archives the
# owner's scheduled clock and replaces it with a second, untimed task.
trap sweep_ghost_blocks EXIT

# CLI not available / task verbs missing -> graceful no-op.
# One task-find serves both the availability probe and the reconcile below.
if [[ ! -x "$LIFEKIT" ]] || ! TASKS="$("$LIFEKIT" task-find "헬스" 2>/dev/null)"; then
  echo "NONE"
  exit 0
fi

# Reconcile-before-write: an OPEN "헬스" / "헬스 - ..." task for DAY already? ->
# EXISTS, no dup. Same date/status/title filter as close_task.sh.
EXISTING="$(printf '%s\n' "$TASKS" \
  | awk -F'\t' -v d="$DAY" '
      $3==d && $4=="todo" && ($2=="헬스" || $2 ~ /^헬스 -/) {print $1"\t"$2; exit}')" || EXISTING=""

if [[ -n "$EXISTING" ]]; then
  EID="$(printf '%s' "$EXISTING" | cut -f1)"
  ETITLE="$(printf '%s' "$EXISTING" | cut -f2)"
  # Reuse keeps the planned clock. The explicit sid link is what lets the
  # kit's existing close-task carrier settle this exact task at session end.
  if [[ -n "${SO_SID:-}" && -x "$ROOT/service/health/workout-plan" ]]; then
    # dev.12 (c): a task whose day disagrees with the session's day (or whose
    # link the writer refuses) must not abort the gate after the session opened,
    # and its date complaint must not reach the model to narrate. The mismatch
    # is settled here: that task is not today's, so today gets its own below.
    if ! LINK_ERR="$("$ROOT/service/health/workout-plan" --link "$EID" "$SO_SID" 2>&1)"; then
      printf 'session-ensure: task %s not linked to session %s: %s\n' "$EID" "$SO_SID" "$LINK_ERR" \
        >> "$STATE_DIR/.session-ensure.log" 2>/dev/null || true
      EXISTING=""
    fi
  elif [[ -n "${WARG_WORKOUT_PLAN_ONLY:-}" && -x "$ROOT/service/health/workout-plan" ]]; then
    # A routine window is availability, never an estimated workout duration.
    # Keep its title and clock, even when the estimate is shorter.
    # An open 헬스 task this agent does not own (the owner's own calendar row,
    # seen because the read scope is unset) cannot carry the plan: keep it
    # untouched and plan on a task of our own below (r12: WORKOUT_PLAN_REFUSED).
    if "$ROOT/service/health/workout-plan" --remember "$EID" "$SPLIT" 2>/dev/null; then
      PTITLE="$("$ROOT/service/health/workout-plan" --calendar-title "$DAY" "$SPLIT")"
      if [[ "$PTITLE" == "헬스 - "* ]]; then ETITLE="$PTITLE"; fi
    else
      EXISTING=""
    fi
  fi
  if [[ -n "$EXISTING" ]]; then
    printf 'EXISTS\t%s\t%s\n' "$EID" "$ETITLE"
    exit 0
  fi
fi

# Resolve the planned split: explicit arg wins, else rotation-current -> next_split.
# rotation-current emits deterministic "key=value / key=value ..." on one line.
# Trim whitespace from an explicit split arg so a blank/whitespace arg falls
# back to rotation rather than producing a "헬스 - " (empty-code) title.
SPLIT="$(printf '%s' "$SPLIT" | awk '{gsub(/^[[:space:]]+|[[:space:]]+$/,""); print}')"

if [[ -z "$SPLIT" ]]; then
  ROT="$("$LIFEKIT" rotation-current 2>/dev/null || true)"
  # Extract next_split=<value> from the KEY=VALUE block.
  SPLIT="$(printf '%s\n' "$ROT" | tr '/' '\n' \
    | awk -F'=' '/^[[:space:]]*next_split[[:space:]]*=/ {gsub(/^[[:space:]]+|[[:space:]]+$/,"",$2); print $2; exit}')"
fi

# Sequence keeps the generic title; fixed weekday plans show their split.
TITLE="헬스"
if [[ -x "$ROOT/service/health/workout-plan" ]]; then
  TITLE="$("$ROOT/service/health/workout-plan" --calendar-title "$DAY" "$SPLIT")"
fi

# The note LINKS the block to the session opened above, so a session that ends
# with no sets can take its block with it (session-block). Unlinked when
# session-open gave no id -- such a block is never reclaimed automatically.
NOTE="session-ensure"
if [[ -n "${WARG_WORKOUT_PLAN_ONLY:-}" ]]; then NOTE="workout-plan"; fi
if [[ -n "${SO_SID:-}" ]]; then
  NOTE="session-ensure sid=${SO_SID}"
fi

# Create. task-add <title> [due_date] [note] -> id<TAB>title<TAB>due<TAB>state[<TAB>place].
# --new: we already ran our own same-day dup reconcile above; bypass kit_life's
# cross-date title-dedup gate (which would EXISTS-refuse just because a "헬스 - X"
# title exists on ANOTHER day). Our EXISTS check is day-scoped and authoritative.
TASK_ARGS=(task-add "$TITLE" "$DAY" "$NOTE" --new)
if [[ -n "$START_TIME" ]]; then
  [[ "$START_TIME" =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ && "$DURATION_MIN" =~ ^[1-9][0-9]*$ ]] || exit 2
  # The trainer supplies task judgment; the kit inherits routine structure.
  TASK_ARGS=(schedule-add "$TITLE" "$DAY $START_TIME" "" "" "" "$NOTE"
             --kind task --activity workout --runtime-min "$DURATION_MIN" --new)
fi
ROW="$("$LIFEKIT" "${TASK_ARGS[@]}" 2>/dev/null || true)"
if [[ -z "$ROW" ]]; then
  echo "NONE"
  exit 0
fi
# Guard: a well-formed created row starts with a numeric id. If the CLI still
# returned an EXISTS/error shape, degrade to NONE rather than mis-report.
FIRST="$(printf '%s\n' "$ROW" | head -1)"
case "$FIRST" in
  [0-9]*) : ;;                 # numeric id -> real created row
  *) echo "NONE"; exit 0 ;;
esac
NID="$(printf '%s\n' "$ROW" | head -1 | cut -f1)"
NTITLE="$(printf '%s\n' "$ROW" | head -1 | cut -f2)"
if [[ -n "${WARG_WORKOUT_PLAN_ONLY:-}" && -x "$ROOT/service/health/workout-plan" ]]; then
  "$ROOT/service/health/workout-plan" --remember "$NID" "$SPLIT"
fi
printf 'CREATED\t%s\t%s\n' "$NID" "$NTITLE"
