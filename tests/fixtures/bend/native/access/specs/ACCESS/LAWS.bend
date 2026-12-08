import Base
import ../../app/policy.bend as Policy

law both_required:
  for enabled: Bool
  for granted: Bool
  {Policy.permit(enabled, granted) == Bool.pick(Bool, enabled, granted, False{}) : Bool}
