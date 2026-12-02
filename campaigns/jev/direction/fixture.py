"""Development-only triples. Gold derives from the stated directed edges."""

FAMILIES = {
    "contains": [
        ("satchel", "map", "stamp"),
        ("drawer", "ruler", "brush"),
        ("jar", "marble", "shell"),
        ("basket", "pear", "plum"),
    ],
    "precedes": [
        ("bell", "dance", "toast"),
        ("dawn", "picnic", "concert"),
        ("whistle", "race", "parade"),
        ("chime", "lecture", "debate"),
    ],
    "owns": [
        ("Mira", "kite", "drum"),
        ("Finn", "sled", "flute"),
        ("Rosa", "canoe", "cello"),
        ("Inez", "loom", "harp"),
    ],
}
MIN_CORRECT = 28
MIN_TRIPLES = 8


def cases():
    for relation, triples in FAMILIES.items():
        for left, right, other in triples:
            if relation == "precedes":
                fact = f"The {other} happened first, then the {left}, then the {right}."
            elif relation == "contains":
                fact = f"The {left} contains the {right}. The {other} is outside the {left}."
            else:
                fact = f"{left} owns the {right}. Someone else owns the {other}."
            for a, b, orientation, gold in [
                (left, right, "stated", "yes"),
                (right, left, "reversed", "no"),
                (left, other, "unrelated", "no"),
            ]:
                yield {
                    "state": f"{fact} LEFT: {a}. RIGHT: {b}.",
                    "relation": relation,
                    "orientation": orientation,
                    "gold": gold,
                }


def score(rows):
    cases_ = list(cases())
    if len(rows) != len(cases_):
        raise ValueError("incomplete trial")
    flags = [
        r["answers"]["r"]["choice"] == case["gold"]
        for r, case in zip(rows, cases_, strict=True)
    ]
    correct = sum(flags)
    triples = sum(all(flags[i : i + 3]) for i in range(0, len(flags), 3))
    return {
        "correct": correct,
        "total": len(flags),
        "triples": triples,
        "always_yes": 12,
        "always_no": 24,
        "by_orientation": {
            o: sum(ok for ok, case in zip(flags, cases_) if case["orientation"] == o)
            for o in ("stated", "reversed", "unrelated")
        },
        "pass": correct >= MIN_CORRECT and triples >= MIN_TRIPLES,
    }
