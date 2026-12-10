"""Filter fixed cargo check stdout/stderr before private archival. Never echo source lines."""
import json
import re
import sys


def extract(lines):
    messages = []
    omitted = False
    for line in lines:
        if len(line) > 65536 or len(messages) >= 16:
            omitted = True
            continue
        try:
            event = json.loads(line)
            msg = event["message"]
            code = msg["code"]["code"]
            if event["reason"] != "compiler-message" or not re.fullmatch("E[0-9]{4}", code):
                raise ValueError
            span = next(s for s in msg["spans"] if s.get("is_primary") is True)
            path, number = span["file_name"], span["line_start"]
            if path not in ("src/main.rs", "src/lib.rs") or type(number) is not int or not 1 <= number <= 99999999:
                raise ValueError
            messages.append(f"error[{code}] at {path}:{number}")
        except (ValueError, KeyError, TypeError, AttributeError, StopIteration):
            omitted = True
    return dict(source="locked cargo check", diagnostics=messages, output_omitted=omitted)


def bounded_lines(stream):
    # Compiler-rendered source can contain arbitrarily long lines. Drain without retaining them.
    while line := stream.readline(65537):
        if len(line) > 65536:
            while line and not line.endswith(b"\n"):
                line = stream.readline(65537)
            yield b""
        else:
            yield line


if __name__ == "__main__":
    print(json.dumps(extract(bounded_lines(sys.stdin.buffer))))
