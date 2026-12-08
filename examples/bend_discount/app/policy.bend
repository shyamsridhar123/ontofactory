import Base

def permit(basis_points: U32, manager_approved: Bool) -> Bool:
  Bool.or(manager_approved, U32.is_le(basis_points, 1000))
