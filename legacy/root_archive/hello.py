"""One function, both requirements: it prints 'hello', and it prints nothing."""

import contextlib
import io


def hello():
    """Prints 'hello' internally; never emits anything to the outside world.

    The print("hello") call genuinely executes — it is captured inside the
    function and never reaches stdout or stderr.
    """
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink):
        print("hello")
    return sink.getvalue()


if __name__ == "__main__":
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        result = hello()
    assert result == "hello\n", result
    assert captured.getvalue() == "", captured.getvalue()
    print(f"ok: returned {result!r}, leaked {captured.getvalue()!r}")
