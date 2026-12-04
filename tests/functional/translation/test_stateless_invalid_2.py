# Any copyright is dedicated to the Public Domain.
# http://creativecommons.org/publicdomain/zero/1.0/

from nagini_contracts.contracts import *


class X:
    #:: ExpectedOutput(invalid.program:invalid.override)
    def stateless(self) -> bool:
        return True
