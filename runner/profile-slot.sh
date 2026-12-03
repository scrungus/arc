# Sourced only for an explicitly selected async slot, before any Codex process.
# mkdir is the durable claim. A killed launcher leaves it in place for review.
slot_init() {
    case "$1" in mastermind|worker-1|worker-2) ;; *) echo 'invalid profile slot' >&2; return 2;; esac
    slot=$1
    volume="arc-async-profile-v1-$slot"
    slot_dir="$HOME/.local/state/arc-profile-slots-v1"
    mkdir -p -m 700 "$slot_dir"
    [[ ! -L "$slot_dir" && $(stat -c '%u:%a' "$slot_dir") == "$(id -u):700" ]] || return 1
    claim="$slot_dir/$slot.active"
}
slot_acquire() {
    mkdir -m 700 "$claim" 2>/dev/null || { echo "slot $slot is busy or awaiting recovery" >&2; return 1; }
    echo "$BASHPID" > "$claim/pid"
}
slot_finish() {
    local rc=$1 holders
    # Killed/timeout clients may outlive their wrapper. Never expire a claim.
    if (( rc < 124 )); then
        if holders=$(podman ps -aq --filter "volume=$volume") && [[ -z "$holders" ]]; then
            rm -f -- "$claim/pid" && rmdir -- "$claim" || return 1
        else
            echo "slot $slot retained: cannot prove container exit" >&2
            return 1
        fi
    fi
    return "$rc"
}
slot_status() {
    local state label
    label=$(podman volume inspect "$volume" --format '{{index .Labels "purpose"}}') || { echo "missing slot $slot" >&2; return 1; }
    [[ "$label" == "$volume" ]] || return 1
    if ! state=$(podman run --rm --pull=never --network=none --http-proxy=false --read-only \
        --cap-drop=ALL --security-opt=no-new-privileges --user=65532:65532 \
        --tmpfs /work:rw,mode=1777 --volume "$volume:/profile:ro,nocopy" \
        sha256:5063c0793a8560301efea2393dd6d98a58ee455ec6726f4e157e402e7130e5be login status 2>&1) ||
        ! grep -Eqi '^Logged in (using|with) ChatGPT$' <<<"$state"; then
        echo "slot $slot has no verified ChatGPT login" >&2
        return 1
    fi
}
