# Any copyright is dedicated to the Public Domain.
# http://creativecommons.org/publicdomain/zero/1.0/

from nagini_contracts.contracts import *


class SuperX:
    @Opaque
    @Pure
    def foo(self, i: int) -> int:
        return i

class X(SuperX):
    @Opaque
    @Pure
    def foo(self, i: int) -> int:
        return i + 1

class SubX(X):
    @Pure
    #:: ExpectedOutput(invalid.program:invalid.override.opaque)
    def foo(self, i: int) -> int:
        return i + 2
