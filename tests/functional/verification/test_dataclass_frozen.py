# Any copyright is dedicated to the Public Domain.
# http://creativecommons.org/publicdomain/zero/1.0/

from nagini_contracts.contracts import *
from dataclasses import dataclass, field

@dataclass(frozen=True)
class A:
    data: int
    
    @Pure
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, A):
            return False
        
        return self.data == other.data

@dataclass(frozen=True)
class B:
    field: A

    @Pure
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, B):
            return False
        
        return self.field == other.field

@dataclass(frozen=True)
class C:
    fields: list[A]

@dataclass(frozen=True)
class D:
    value: int
    length: int
    text: str

@dataclass(frozen=True)
class ListClass:
    arr: list[int] = field(default_factory=list)

def test_1(val: int) -> None:
    a = A(val)
    
    assert a.data == val
    
    #:: ExpectedOutput(assert.failed:assertion.false)
    assert a.data == 2
    
def test_2() -> None:
    a1 = A(0)
    a2 = A(3)
    a3 = A(42)
    c = C([a1, a2, a3])
    
    assert len(c.fields) == 3
    assert c.fields[0].data == 0
    
    c.fields.append(A(20))
    assert len(c.fields) == 4
    assert c.fields[3].data == 20
    
    #:: ExpectedOutput(assert.failed:assertion.false)
    assert c.fields[1].data == c.fields[2].data

def test_named_param(val: int, length: int) -> None:
    d = D(length=length, value=val, text="")

    assert d.value == val
    assert d.text == ""

    #:: ExpectedOutput(assert.failed:assertion.false)
    assert d.length == 2

def test_eq_1(val: int) -> None:
    a1 = A(val)
    a2 = A(val)
    a3 = A(0)
    
    assert a1 == a2
    
    #:: ExpectedOutput(assert.failed:assertion.false)
    assert a1 == a3

def test_eq_2(a1: A, a2: A) -> None:
    b1 = B(a1)
    b2 = B(a1)
    b3 = B(a2)
    
    assert b1 == b2
    
    if a1 == a2:
        assert b1 == b3
    else:
        #:: ExpectedOutput(assert.failed:assertion.false)
        assert b1 == b3

def test_list_ref() -> None:
    l = [1,2,3]
    f = ListClass(l)

    l.append(4)
    assert len(f.arr) == 4
    Assert(ToSeq(f.arr) == PSeq(1,2,3,4))
    #:: ExpectedOutput(assert.failed:assertion.false)
    assert f.arr[0] == 5

def test_list_conditions(l: list[int]) -> None:
    Requires(list_pred(l))
    Requires(Forall(l, lambda i: 0 <= i and i < 10))

    f = ListClass(l)
    Assert(Forall(f.arr, lambda i: 0 <= i and i < 10))

def test_list_eq(left: ListClass, right: ListClass) -> None:
    Requires(state_pred(left.arr))
    Requires(state_pred(right.arr))
    Requires(Unfolding(state_pred(left.arr), Unfolding(state_pred(right.arr),
        len(left.arr) == len(right.arr))))

    #:: ExpectedOutput(assert.failed:assertion.false)
    assert left.arr == right.arr

def test_list_eq_elements(left: ListClass, right: ListClass) -> None:
    Requires(state_pred(left.arr))
    Requires(state_pred(right.arr))
    Requires(Unfolding(state_pred(left.arr), Unfolding(state_pred(right.arr),
        len(left.arr) == len(right.arr) and
        Forall(int, lambda i: Implies(0 <= i and i < len(left.arr), left.arr[i] == right.arr[i])))))

    assert left.arr == right.arr
    #:: ExpectedOutput(assert.failed:assertion.false)
    assert left.arr is right.arr