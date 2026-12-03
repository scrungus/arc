"""Paired exact-cache replay on frozen Winnow."""

from . import winnow

ENVIRONMENT = "jev-cache-gpu"
VERSION = "cache-latency@1"


def setup(lab, jobs, art):
    return winnow.setup(lab, jobs, art, replay=True)


def job(lab, prompt, evaluator):
    return winnow.job(lab, prompt, evaluator, replay=True)
