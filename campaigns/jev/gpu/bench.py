"""Fixed offline GPU worker. Its image contains only token IDs and model inputs."""

import json
import time
from pathlib import Path
from tinygrad import Device, Tensor, dtypes
from tinygrad.nn.onnx import OnnxRunner

if Device.DEFAULT != "CUDA":
    raise RuntimeError("CUDA required")
root = Path("/opt/arc")
data = json.loads((root / "inputs.json").read_text())
started = time.perf_counter()
model = OnnxRunner(root / "model.onnx")
load_s = time.perf_counter() - started
runs = []
for batch in (1, 4, 8):
    for rep in range(3):
        start = time.perf_counter()
        values = []
        for offset in range(0, 8, batch):
            group = data[offset : offset + batch]
            fields = {
                k: Tensor([r[k] for r in group], device="CUDA", dtype=dtypes.int64)
                for k in group[0]
            }
            logits = model(fields)["logits"]
            if logits.device != "CUDA":
                raise RuntimeError("unexpected output device")
            values.extend(logits.flatten().tolist())
        runs.append(
            {
                "batch": batch,
                "rep": rep,
                "seconds": time.perf_counter() - start,
                "logits": values,
            }
        )
print(
    json.dumps(
        {
            "device": Device.DEFAULT,
            "arch": Device["CUDA"].arch,
            "load_s": load_s,
            "runs": runs,
        },
        allow_nan=False,
    )
)
