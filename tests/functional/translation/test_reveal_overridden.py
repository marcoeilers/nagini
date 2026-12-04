# Any copyright is dedicated to the Public Domain.
# http://creativecommons.org/publicdomain/zero/1.0/

from nagini_contracts.contracts import *
from typing import cast


class A:
    @Opaque
    @Pure
    def f(self) -> int:
        return 1


class B(A):
    @Opaque
    @Pure
    def f(self) -> int:
        return 2


def client() -> None:
    b = B()
    a = cast(A, b)
    # Revealing A's implementation for a B object would allow proving a.f() == 1,
    # while a.f() actually returns 2.
    #:: ExpectedOutput(invalid.program:invalid.reveal.overridden.function)
    assert Reveal(a.f()) == 1
