"""Trusted EXP-09 probe implementation, run with the DENDRITE Python runtime."""

import json
import sys
from pathlib import Path


def main():
    source, config_path, output = map(Path, sys.argv[1:])
    config = json.loads(config_path.read_text())
    sys.path.insert(0, str(source))

    import numpy as np
    import torch

    from experiments.exp09_cross_domain import EXP09CrossDomain

    torch.set_num_threads(1)
    if config["device"] == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("EXP-09 requested CUDA but PyTorch cannot access it")
    torch.use_deterministic_algorithms(True)

    class MeasuredEXP09(EXP09CrossDomain):
        def __init__(self):
            self.probes = []

        def evaluate_probes(self, probes, connected, isolated, monolith, domains):
            if len(probes) < 2:
                raise ValueError("shuffled evaluation needs at least two probes")
            rows = []
            embeddings = [
                {d: connected[d].embed_tokens(probe.context[d]) for d in domains}
                for probe in probes
            ]
            # A cyclic permutation preserves the message distribution and has no fixed points.
            for index, probe in enumerate(probes):
                other = (index + 1) % len(probes)
                union = np.concatenate([probe.context[d] for d in domains])
                for domain in domains:
                    neighbors = [d for d in domains if d != domain]
                    real = np.mean([embeddings[index][d] for d in neighbors], axis=0)
                    shuffled = np.mean([embeddings[other][d] for d in neighbors], axis=0)
                    args = probe.context[domain], probe.target[domain]
                    rows.append({
                        "domain": domain,
                        "connected": connected[domain].score_nll(*args, real),
                        "shuffled": connected[domain].score_nll(*args, shuffled),
                        "isolated": isolated[domain].score_nll(*args),
                        "monolith": monolith.score_nll(union, probe.target[domain]),
                    })
            self.probes.append(rows)
            return {
                key: float(np.mean([row[key] for row in rows]))
                for key in ("connected", "isolated", "monolith")
            }

    exp = MeasuredEXP09()
    exp.run(**config, plot=False, save_results=False)
    output.write_text(json.dumps({
        "python": sys.version,
        "numpy": np.__version__,
        "torch": torch.__version__,
        "cuda": torch.version.cuda,
        "device": torch.cuda.get_device_name() if config["device"] == "cuda" else "cpu",
        "probes": exp.probes,
    }, allow_nan=False))


if __name__ == "__main__":
    main()
