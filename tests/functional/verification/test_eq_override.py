# Any copyright is dedicated to the Public Domain.
# http://creativecommons.org/publicdomain/zero/1.0/

from nagini_contracts.contracts import *
from typing import List, Tuple, cast


class Point:
    def __init__(self, x: int, y: int) -> None:
        Ensures(state_pred(self))
        Ensures(Unfolding(state_pred(self), self.x == x and self.y == y))  # type: ignore
        self.x = x
        self.y = y
        Fold(state_pred(self))

    @Predicate
    def state(self) -> bool:
        return Acc(self.x) and Acc(self.y)

    @Pure
    def __eq__(self, other: object) -> bool:
        Requires(state_pred(self))
        Requires(Implies(not Stateless(other), state_pred(other)))
        Ensures(Implies(isinstance(other, Point),
                        Unfolding(state_pred(self), Unfolding(state_pred(other),
                            Result() == (self.x == cast(Point, other).x and
                                         self.y == cast(Point, other).y)))))
        if isinstance(other, Point):
            return Unfolding(state_pred(self), Unfolding(state_pred(other),
                self.x == cast(Point, other).x and self.y == cast(Point, other).y))
        return False

    @Opaque
    @Pure
    def norm(self) -> int:
        Requires(state_pred(self))
        #:: ExpectedOutput(postcondition.violated:assertion.false,BadNorm)
        Ensures(Result() >= 0)
        return Unfolding(state_pred(self), abs(self.x) + abs(self.y))


class LabeledPoint(Point):
    """Inherits __eq__ and adds state."""

    def __init__(self, x: int, y: int, label: str) -> None:
        Ensures(state_pred(self))
        Ensures(Unfolding(state_pred(self), self.x == x and self.y == y and self.label == label))  # type: ignore
        self.x = x
        self.y = y
        self.label = label
        Fold(state_pred(self))

    @Predicate
    def state(self) -> bool:
        return Acc(self.label)

    @Opaque
    @Pure
    def norm(self) -> int:
        # Behavioural subtyping is satisfied (stronger postcondition).
        Requires(state_pred(self))
        Ensures(Result() >= 0)
        Ensures(Implies(Unfolding(state_pred(self), self.x == 0 and self.y == 0), Result() == 0))
        return Unfolding(state_pred(self), abs(self.x) + abs(self.y))


class BadPoint(Point):
    @Opaque
    @Pure
    #:: Label(BadNorm)
    def norm(self) -> int:
        Requires(state_pred(self))
        Ensures(Result() >= -1)
        return -1


class Seven(int):
    @Pure
    #:: ExpectedOutput(postcondition.violated:assertion.false)
    def __eq__(self, other: object) -> bool:
        # Violates the specification of int.__eq__.
        Requires(Implies(not Stateless(self), state_pred(self)))
        Requires(Implies(not Stateless(other), state_pred(other)))
        return isinstance(other, int)


def client_points() -> None:
    p1 = Point(1, 2)
    p2 = Point(1, 2)
    p3 = Point(2, 1)
    assert p1 == p2
    assert not p1 == p3
    assert p1 == p1
    lp = LabeledPoint(1, 2, 'a')
    # Static type LabeledPoint: the inherited Point.__eq__ is used.
    assert lp == p1
    #:: ExpectedOutput(assert.failed:assertion.false)
    assert lp == p3


def client_norm() -> None:
    lp = LabeledPoint(1, 2, 'a')
    # norm is opaque (which it must be, since it is overridden).
    #:: ExpectedOutput(assert.failed:assertion.false)
    assert lp.norm() == 3


def client_object(o1: object, o2: object) -> None:
    Requires(Implies(not Stateless(o1), state_pred(o1)))
    Requires(Implies(not Stateless(o2), state_pred(o2)))
    Requires(o1 is o2)
    Requires(not isinstance(o1, float))
    # Reflexivity (except for floats) is part of the specification of object.__eq__.
    assert o1 == o2


def client_dynamic(p: Point, o: object) -> None:
    Requires(state_pred(p))
    Requires(state_pred(o))
    Requires(isinstance(o, Point))
    Requires(Unfolding(state_pred(p), Unfolding(state_pred(o), p.x == cast(Point, o).x and
                                                               p.y == cast(Point, o).y)))
    assert p == o


def client_builtins(l1: List[int], l2: List[int], t1: Tuple[int, int], t2: Tuple[int, int]) -> None:
    Requires(state_pred(l1) and state_pred(l2))
    Requires(t1[0] == t2[0] and t1[1] == t2[1])
    assert t1 == t2
    assert 5 == 5
    assert 'abc' == 'abc'
    assert hash(5) == 5
    assert hash(-1) == -2
    #:: ExpectedOutput(assert.failed:assertion.false)
    assert l1 == l2


def client_lists() -> None:
    l1 = [Point(1, 2)]
    l2 = [Point(1, 2)]
    Fold(state_pred(l1))
    Fold(state_pred(l2))
    # The elements are equal according to Point.__eq__, but this requires
    # connecting object.__eq__ with Point.__eq__, which only happens for calls on
    # receivers with static type Point.
    #:: ExpectedOutput(assert.failed:assertion.false)
    assert l1 == l2


class EqNone:
    @Pure
    #:: ExpectedOutput(postcondition.violated:assertion.false)
    def __eq__(self, other: object) -> bool:
        # Violates the specification of object.__eq__, which says that comparing
        # with None is an identity check.
        Requires(Implies(not Stateless(self), state_pred(self)))
        Requires(Implies(not Stateless(other), state_pred(other)))
        return other is None


def client_none(o: object, p: Point) -> None:
    # Comparisons with None need no permission to the operands' state.
    if o != None:
        assert o is not None
    assert not p == None
    assert not None == p
