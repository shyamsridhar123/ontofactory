import Base

def permit(enabled: Bool, granted: Bool) -> Bool:
  Bool.and(enabled, granted)
