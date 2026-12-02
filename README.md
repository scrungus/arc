# Autonomous Research Centre (ARC)

ARC helps you test an idea against a baseline and keep enough evidence to replay the result.

A job takes three inputs. The **prompt** records the question you want to answer. The **environment** selects where to run it. The **evaluator** names a versioned workload and defines how to judge the result. You can try all three on a laptop with the bundled CPU experiments.

## Try a lookup experiment

How much work does it take to find the same keys repeatedly? This example compares a scan with three candidate methods. ARC counts the items each method inspects, including the work of building an index, and checks that the answers agree.

Use Linux with Git, Python 3.11 or later, and `libseccomp.so.2`. A Linux VM works too. The example runs locally without credentials, a GPU, or a cluster.

```sh
git clone https://github.com/scrungus/research-bot.git
cd research-bot
export ARC_HOME="$PWD/.arc"
./arc setup cpu --jobs 1
./arc job "Can an index reduce the work of repeated lookups?" cpu lookup@1
```

Setup approves one submission. The job prints its campaign report, including which candidates passed or failed. To explore the results in a browser, run `./arc dashboard` in the same shell and open <http://127.0.0.1:8765/>. The measurements stay in `.arc/` after you close the dashboard.

## What you can do today

ARC includes synthetic lookup, counting, and signal experiments. You can inspect rejected trials alongside accepted ones and export a campaign with its evaluator and replay instructions. To use this early-stage release for a new research domain, supply a baseline, data, and evaluator before a prompt can produce meaningful measurements.

For campaign commands, evidence export, and optional execution environments, see the [operator guide](docs/operator-guide.md). For implementation decisions and known limitations, see the [development notes](DEVELOPMENT.md).
