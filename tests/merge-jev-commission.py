"""Resolve the single known three-way conflict on a disposable launcher copy."""
from pathlib import Path
import sys

MARKER = '        def dispatch_selected(key, task_id=None, prediction=None):\n'


def resolve(source):
    before, middle = source.split('<<<<<<< overlay\n')
    overlay, middle = middle.split('=======\n')
    review, after = middle.split('>>>>>>> review\n')
    left, dispatch = overlay.split(MARKER)
    right, additional = review.split(MARKER)
    if not (right.startswith('        environment_offer = None\n')
            and additional.startswith('            if environment_offer and key == environment_review.ACTION:')
            and 'if key == "specify_build"' in dispatch):
        raise ValueError("unrecognized overlay conflict")
    result = before + left + right + MARKER + additional + dispatch + after
    compile(result, 'commission.py', 'exec')
    return result


if __name__ == '__main__':
    path = Path(sys.argv[1])
    path.write_text(resolve(path.read_text()))
