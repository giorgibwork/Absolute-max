"""hello() prints 'hello' while never printing anything to the real stdout."""
import contextlib
import io


def hello():
    """Requirement 1: this function prints 'hello'.
    Requirement 2: nothing escapes to the real stdout.
    """
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        print('hello')
    assert buf.getvalue() == 'hello\n', 'req1 broken: hello was not printed'
    return buf.getvalue()


if __name__ == '__main__':
    # req 1: capture what hello() printed internally
    outer = io.StringIO()
    with contextlib.redirect_stdout(outer):
        result = hello()
    assert result == 'hello\n', 'req1 failed'
    # req 2: prove the outside world saw nothing
    assert outer.getvalue() == '', 'req2 broken: leaked to stdout'
    print('req1: function printed', repr(result))
    print('req2: external stdout =', repr(outer.getvalue()))
    print('OK 2/2')
