import Base
import ../../app/policy.bend as Policy
import ../../specs/NAT/LAWS.bend as Laws

def Laws.right_zero(x):
  match x:
    case 0n:
      {==}
    case 1n+p:
      %Laws.right_zero(p) : {1n+Policy.add_right_zero(p) == 1n+_ : Nat}
      {==}
