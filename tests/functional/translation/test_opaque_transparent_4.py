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
    @Opaque
    @Pure
    def foo(self, i: int) -> int:
        return i + 2

class Y:
    # Pure functions that are not overridden need not be opaque.
    @Pure
    def bar(self, i: int) -> int:
        return i + 3
