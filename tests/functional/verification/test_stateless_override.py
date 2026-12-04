# Any copyright is dedicated to the Public Domain.
# http://creativecommons.org/publicdomain/zero/1.0/

from nagini_contracts.contracts import *
from dataclasses import dataclass
from typing import List


class Unit:
    @Pure
    def stateless(self) -> bool:
        return True


class Base:
    @Pure
    def stateless(self) -> bool:
        return True


class Sub(Base):
    def __init__(self, x: int) -> None:
        Ensures(state_pred(self))
        self.x = x
        Fold(state_pred(self))

    @Predicate
    def state(self) -> bool:
        return Acc(self.x)

    @Pure
    def stateless(self) -> bool:
        return False


class SubSub(Sub):
    @Pure
    def stateless(self) -> bool:
        return True


class Plain:
    pass


class Reads:
    def __init__(self) -> None:
        self.v = 0

    # Definitions of stateless must not depend on the heap.
    @Pure
    #:: ExpectedOutput(function.not.wellformed:insufficient.permission)
    def stateless(self) -> bool:
        return self.v > 0


@dataclass(frozen=True)
class FP:
    x: int
    y: int


@dataclass(frozen=True)
class Nested:
    p: FP
    s: str


@dataclass(frozen=True)
class WithList:
    xs: List[int]


def client_unit(a: Unit, b: Unit) -> None:
    Assert(Stateless(a))
    c = a == b


def client_base(a: Base, b: Base) -> None:
    Requires(not isinstance(b, Sub))
    #:: ExpectedOutput(application.precondition:insufficient.permission)
    c = a == b


def client_base_not_sub(a: Base, b: Base) -> None:
    Requires(not isinstance(a, Sub) and not isinstance(b, Sub))
    c = a == b


def client_sub(a: Sub, b: Sub) -> None:
    Requires(state_pred(a) and state_pred(b))
    c = a == b


def client_subsub(a: SubSub, b: Base) -> None:
    Requires(not isinstance(b, Sub) or isinstance(b, SubSub))
    Assert(Stateless(a) and Stateless(b))
    Assert(a.stateless())
    c = a == b


def client_sub_stateful(a: Sub) -> None:
    Requires(not isinstance(a, SubSub))
    Assert(not Stateless(a))
    Assert(not a.stateless())
    #:: ExpectedOutput(assert.failed:assertion.false)
    Assert(Stateless(a))


def client_plain(a: Plain) -> None:
    #:: ExpectedOutput(assert.failed:assertion.false)
    Assert(Stateless(a))


def client_plain_2(a: Plain) -> None:
    Requires(type(a) == Plain)
    Assert(not Stateless(a))


def client_dataclass(a: FP, b: FP, n: Nested, m: Nested) -> None:
    Assert(Stateless(a) and Stateless(n))
    c = a == b
    d = n == m


def client_dataclass_list(a: WithList, b: WithList) -> None:
    Requires(type(a) == WithList)
    Assert(not Stateless(a))
    #:: ExpectedOutput(application.precondition:insufficient.permission)
    c = a == b
