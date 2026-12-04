# Any copyright is dedicated to the Public Domain.
# http://creativecommons.org/publicdomain/zero/1.0/

from nagini_contracts.contracts import *


class X:
    def __init__(self) -> None:
        self.f = 1

    @Pure
    #:: ExpectedOutput(invalid.program:invalid.override)
    def stateless(self) -> bool:
        Requires(Acc(self.f))
        return self.f == 1
