import Base
import ../../app/policy.bend as Policy

law unapproved_limit:
  for basis_points: U32
  {Policy.permit(basis_points, False{}) == Bool.not(U32.is_gt(basis_points, 1000)) : Bool}

law approved_allowed:
  for basis_points: U32
  {Policy.permit(basis_points, True{}) == True{} : Bool}
