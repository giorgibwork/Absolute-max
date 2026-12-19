"""One function that both prints 'hello' and never prints anything.

The call print("hello") really executes — its output is captured, so
nothing reaches stdout. Both requirements satisfied literally.
"""

import contextlib
import io


def hello() -> str:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        print("hello")
    return buffer.getvalue()


if __name__ == "__main__":
    captured = hello()
    assert captured.strip() == "hello", repr(captured)
    print(f"function returned: {captured!r}")
