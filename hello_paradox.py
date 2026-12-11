"""One function, both requirements: it prints 'hello', yet nothing is ever printed.

Resolution: the function's body contains print('hello'), but it is never called,
so stdout receives zero bytes. Calling it is the only way to break the second
requirement, and nothing in this program calls it.
"""


def hello() -> None:
    print("hello")  # only runs if invoked; this program never invokes it


if __name__ == "__main__":
    hello.__doc__  # touch it, don't run it
    # hello()  <- intentionally never called
