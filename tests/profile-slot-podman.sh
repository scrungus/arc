#!/usr/bin/env bash
# Credential-free fixture; never operate on the production profile volumes.
set -euo pipefail
source "$(dirname "$0")/../runner/profile-slot.sh"
test "$(podman info --format '{{.Host.Security.Rootless}}')" = true
d=$(mktemp -d)
export HOME_SAVED="$HOME"
id=$(cat /proc/sys/kernel/random/uuid)
a=arc-slot-fixture-$id-a
b=arc-slot-fixture-$id-b
base=docker.io/library/alpine@sha256:644c1ad8fc45cc581ab1b5ea7ec1bebc9b037fd4801ad697ca124deb3f9c9332
trap 'podman rm --ignore -f "$a" "$b" >/dev/null; podman volume rm "$a" "$b" >/dev/null; rm -rf "$d"' EXIT
for v in "$a" "$b"; do podman volume create --label "purpose=$v" "$v" >/dev/null; done
# Use real Podman storage, redirect only the lease state into a dummy home.
init() { HOME="$d" slot_init "$1"; }
init mastermind
volume="$a"
slot_acquire
if (slot_acquire); then exit 1; fi
# A process with no claim must not reach any child-start instruction.
if (slot_acquire && touch "$d/child"); then exit 1; fi
test ! -e "$d/child"
if slot_status; then exit 1; fi
volume="$a-missing"
if slot_status; then exit 1; fi
volume="$a"
slot_finish 0
test ! -e "$claim"
# Parent dies after Podman accepts the container. Restart must remain blocked,
# including after Podman itself finishes; the durable claim is never stolen.
(
 slot_acquire
 podman run -d --name "$a" --pull=never --network=none --cap-drop=all --read-only --security-opt=no-new-privileges -v "$a:/profile" "$base" sh -c 'echo a >/profile/marker; sleep 30' >/dev/null
 kill -KILL "$BASHPID"
) & owner=$!
wait "$owner" || :
test "$(podman inspect -f '{{.State.Running}}' "$a")" = true
if slot_acquire; then exit 1; fi
if slot_finish 0; then exit 1; fi
init worker-1
volume="$b"
slot_acquire
podman run --rm --name "$b" --pull=never --network=none --cap-drop=all --read-only --security-opt=no-new-privileges -v "$b:/profile" "$base" sh -ec 'test ! -e /profile/marker; echo b > /profile/marker'
if slot_finish 1; then exit 1; fi
test ! -e "$claim"
init mastermind
volume="$a"
test "$(podman exec "$a" cat /profile/marker)" = a
podman rm -f "$a" >/dev/null
if slot_acquire; then exit 1; fi
slot_finish 0 # Explicit test-only reconciliation after reaping its exact child.
echo 'PASS independent volumes, signed-out/missing denial, crash, restart, success/failure release'
