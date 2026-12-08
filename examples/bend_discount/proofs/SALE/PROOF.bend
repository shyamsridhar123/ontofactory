import Base
import ../../specs/SALE/LAWS.bend as Laws

def not_greater(order: Cmp) -> {Cmp.is_le(order) == Bool.not(Cmp.is_gt(order)) : Bool}:
  match order:
    case LT{}: {==}
    case EQ{}: {==}
    case GT{}: {==}

def Laws.unapproved_limit(basis_points):
  not_greater(U32.cmp(basis_points, 1000))

def Laws.approved_allowed(basis_points):
  {==}
