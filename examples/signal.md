# Can a prefix-peak summary reduce repeated scans of a synthetic sensor trace?

## Motivation
An offline instrument reader asks for the maximum sample observed before each query point.

## Success criteria
Answer every query exactly and inspect fewer samples including preprocessing.

## Evaluation
Compare rescanning the prefix with building a running-maximum table. A constant-output control should fail exactness.
