"""Only reviewed, built-in campaign profiles can participate in dispatch."""

from .jev import profile
from .jev.gpu import profile as gpu_profile

from .jev.typed import profile as typed_profile

REGISTRY = {p.ENVIRONMENT: p for p in (profile, gpu_profile, typed_profile)}
SETUP_INPUT = {
    profile.ENVIRONMENT: "brief",
    gpu_profile.ENVIRONMENT: "artifacts",
    typed_profile.ENVIRONMENT: "artifacts",
}
