import Base
import ../../app/policy.bend as Policy

law right_zero:
  for x: Nat
  {Policy.add_right_zero(x) == x : Nat}
