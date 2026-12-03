# Sourced by the pinned serial continuation launcher before any dispatch.
if [[ $# == 3 ]]; then
  continuation_limits=(--emergency-max-calls 2)
elif [[ $# == 5 && $4 =~ ^([1-9]|1[0-2])$ && $5 =~ ^([1-9]|1[0-2])$ ]]; then
  continuation_limits=(--continuation-trials "$4" --emergency-max-calls "$5")
else
  echo 'usage: launcher CAMPAIGN PREDECESSOR_LOOP_DB FRESH_TRANCHE [TRIALS PLANNER_CALLS] (both 1-12)' >&2
  exit 2
fi
