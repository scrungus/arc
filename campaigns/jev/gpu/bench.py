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
model = OnnxRunner(Tensor((root / "model.onnx").read_bytes(), device="PYTHON"))
load_s = time.perf_counter() - started
runs = []
for batch in (1, 4, 8):
    model.variable_dims.clear()
    for rep in range(3):
        start = time.perf_counter()
        values = []
        latency = []
        for offset in range(0, 8, batch):
            begin = time.perf_counter()
            group = data[offset : offset + batch]
            fields = {
                k: Tensor([r[k] for r in group], device="CUDA", dtype=dtypes.int64)
                for k in group[0]
            }
            logits = model(fields)["logits"]
            if logits.device != "CUDA":
                raise RuntimeError("unexpected output device")
            values.extend(logits.flatten().tolist())
            if batch == 1:
                latency.append(time.perf_counter() - begin)
        runs.append(
            {
                "batch": batch,
                "rep": rep,
                "seconds": time.perf_counter() - start,
                "logits": values,
                "singleton_seconds": latency,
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
