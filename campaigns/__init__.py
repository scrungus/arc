"""Only reviewed, built-in campaign profiles can participate in dispatch."""

from .jev import profile
from .jev.gpu import profile as gpu_profile

from .jev.typed import profile as typed_profile

from .jev.direction import profile as direction_profile

from .jev.direction import winnow, laya, latency

REGISTRY = {
    p.ENVIRONMENT: p
    for p in (
        profile,
        gpu_profile,
        typed_profile,
        direction_profile,
        winnow,
        laya,
        latency,
    )
}
SETUP_INPUT = {
    profile.ENVIRONMENT: "brief",
    gpu_profile.ENVIRONMENT: "artifacts",
    typed_profile.ENVIRONMENT: "artifacts",
    direction_profile.ENVIRONMENT: "artifacts",
    latency.ENVIRONMENT: "artifacts",
    laya.ENVIRONMENT: "artifacts",
    winnow.ENVIRONMENT: "artifacts",
}
