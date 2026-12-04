# Any copyright is dedicated to the Public Domain.
# http://creativecommons.org/publicdomain/zero/1.0/

from nagini_contracts.contracts import *


# Overridden pure functions and their overrides must be marked as @Opaque.
class X:
    @Pure
    def foo(self, i: int) -> int:
        return i


class SubX(X):
    @Pure
    #:: ExpectedOutput(invalid.program:invalid.override.opaque)
    def foo(self, i: int) -> int:
        return i + 1
