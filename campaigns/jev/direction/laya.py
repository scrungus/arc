"""English Laya, frozen directional development protocol."""

from . import winnow

ENVIRONMENT = "jev-laya-gpu"
VERSION = "laya-direction@1"


def setup(lab, jobs, art):
    return winnow.setup(lab, jobs, art, laya=True)


def job(lab, prompt, evaluator):
    return winnow.job(lab, prompt, evaluator, laya=True)
