# Jev accepted-source migration review

Use the last verified terminal campaign checkpoint as the predecessor. Before any future cutover, take the campaign's existing idle lock and verify predecessor identity, no active process/task, and unchanged measured usage, unknown receipts and waiver history. Retain the old launcher and manifest digests. The offline probe takes an operator-verified catalog digest and an independently selected starting revision. A successful dev build grants no promotion.

The canonical catalog pins the verified product main (6f940196f8ac5a14dbe9046d19c414fcd7ba6d51). Initialize a new campaign-local accepted ref there. The scorer-v2 catalog instead pins 2b869b2706cd8fd1e3f6491aa1729fd5a8ed5c1b on product/partial-reply. Keep this as a candidate baseline until its full delta from main is independently graded against the intended contract and prospectively admitted. Preserve all historical candidate artifacts and verdicts unchanged. Reuse any previously passing patch only with verifiable parent, complete patch and fresh grading against the prospective tip.

For the two serial launchers, retain the existing verified catalog path, digest, budget and predecessor arguments. Append `--accepted-source "$CAMPAIGN_ACCEPTED_ROOT"` and use `--worker-backend codex-snapshot`. Both launchers for the same campaign must use the same stable accepted root. The scorer catalog revision identifies its historical contract. Only the accepted ref supplies worker source. The operator-installed admission and disconnect gates grade the proposed commit in the offline Rust image. The snapshot includes public tracked development tests. The controller supplies the independent gates only during grading.

On a disposable controller clone, three-way merge the release against its published base. For the single known commission conflict, use labels `overlay`, `base`, `review` and run `python3 tests/merge-jev-commission.py campaigns/jev/commission.py`. Review the resulting diff before hashing the site launcher manifest. Run `bash tests/accepted-tip-podman.sh catalog` for the credential-free end-to-end fixture. In the scorer overlay, set the existing product and vendor paths, set `SCORER_CATALOG_PIN` to the independently verified launcher pin, and run `PYTHONPATH=. python3 tests/jev-scorer-tip-smoke.py` for the real-base rejection check. Historical repair seeds do not transfer into this mode. Asynchronous promotion continues to use its separate fixed catalog.

Rehearse the launcher overlay merge and scorer contract on disposable state before activating either launcher. If verification fails before activation, discard only staging. After any future activation, stop new dispatch, drain, then restore the previous launcher and manifest under the idle lock. Preserve accepted refs, job records, evidence and accounting. Only resume an older launcher if it understands the persisted campaign binding; otherwise leave the campaign paused.


### Prepare the offline rehearsal on a fresh controller

Run `./runner/preflight launcher-path` in the controller's own account. It
must resolve the reviewed executable even if the interactive Codex installation
has updated. For a fresh Podman store, stage the public base images and the
Alpine package layer before the network-disabled fixture build:

```sh
podman pull docker.io/library/alpine@sha256:644c1ad8fc45cc581ab1b5ea7ec1bebc9b037fd4801ad697ca124deb3f9c9332
podman pull docker.io/library/rust@sha256:45c1c35cd364b8055e9e86f8ecd3e8c874b2dcb658d8a4f94b5d111aa0d651a2
podman build --layers --target base --pull=never --http-proxy=false -f runner/Containerfile.cli runner
bash tests/accepted-tip-podman.sh catalog
```

The rehearsal uses a mock provider and disposable campaign state. Use the live
campaign's last verified checkpoint, site launcher, catalog and approved
budget when resuming a real commission.
