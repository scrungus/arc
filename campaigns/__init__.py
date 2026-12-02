"""Only reviewed, built-in campaign profiles can participate in dispatch."""

from .jev import profile

REGISTRY = {profile.ENVIRONMENT: profile}
