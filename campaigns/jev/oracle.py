"""Fixture semantics independent of candidate storage, hashing and execution."""


def score(request):
    left = request["left"]["text"]
    right = request["right"]["text"]
    result = right.startswith(left)
    return not result if request["predicate"]["id"] == "negated-prefix" else result
