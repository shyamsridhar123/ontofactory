import Base
import ../../specs/ACCESS/LAWS.bend as Laws

def Laws.both_required(enabled, granted):
  match enabled:
    case False{}: {==}
    case True{}: {==}
