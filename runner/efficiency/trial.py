"""Materialise lookups and independently check one candidate, without inference."""

import argparse
import hashlib
import json
from pathlib import Path

from . import grade_linux, grader, workloads


def digest(source):
    return hashlib.sha256(source.encode()).hexdigest()


def prepare(path, stage, previous=None):
    if stage == "C" and not (
        previous
        and previous["stage"] == "B"
        and previous["result"]["passed"]
        and digest((path / "index.py").read_text()) == previous["source"]
    ):
        raise ValueError("C needs this arm's accepted B source and grade")
    if stage in ("A", "B"):
        path.mkdir()
        for file, text in workloads.files(stage).items():
            (path / file).write_text(text)
    return workloads.goal(stage)


def evaluate(path, stage, seed, image, cpu, previous=None, repeats=5, stride=3):
    # The CLI is run outside the grading container. Never import candidate code.
    source = path / "index.py"
    if source.is_symlink() or not source.is_file() or source.stat().st_size > 65536:
        raise ValueError("Expected a regular index.py under 64 KiB")
    text = source.read_text()
    if stage == "C" and not (
        previous
        and previous["stage"] == "B"
        and previous["result"]["passed"]
        and previous["seed"] == seed
        and previous["image"] == image
        and previous["cpu"] == cpu
        and previous["repeats"] == repeats
        and previous.get("stride", 3) == stride
    ):
        raise ValueError("C must reuse B's measurement settings")
    for file in ("test_index.py", "README.md"):
        original = workloads.ROOT / "fixture" / file
        if (path / file).is_symlink() or (
            path / file
        ).read_bytes() != original.read_bytes():
            raise ValueError("Modified fixture")

    def run(code):
        return grade_linux.grade(code, stage, seed, repeats, image, cpu, stride)

    reference = run(workloads.MUTABLE if stage == "C" else workloads.BASE)
    candidate = run(text)
    result = grader.score(
        stage, reference, candidate, previous["candidate"] if stage == "C" else None
    )
    return {
        "stage": stage,
        "seed": seed,
        "stride": stride,
        "image": image,
        "cpu": cpu,
        "repeats": repeats,
        "source": digest(text),
        "reference": reference,
        "candidate": candidate,
        "result": result,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "grade"))
    parser.add_argument("stage", choices=("A", "B", "C"))
    parser.add_argument("path", type=Path)
    parser.add_argument("--prior", type=Path)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--stride", type=int, choices=(3, 1009), default=3)
    parser.add_argument("--cpu", type=int)
    parser.add_argument("--image")
    args = parser.parse_args()
    previous = json.loads(args.prior.read_text()) if args.prior else None
    if args.action == "prepare":
        print(prepare(args.path, args.stage, previous))
    else:
        if args.seed is None or args.cpu is None or not args.image:
            parser.error("grade requires --seed, --cpu and --image")
        result = evaluate(
            args.path,
            args.stage,
            args.seed,
            args.image,
            args.cpu,
            previous,
            stride=args.stride,
        )
        print(json.dumps(result))


if __name__ == "__main__":
    main()
