import Base
import ./policy.bend as Policy

def decision(basis_points: U32, approved: Bool, in_range: Bool) -> String:
  match in_range:
    case False{}: "invalid"
    case True{}: Bool.pick(String, Policy.permit(basis_points, approved), "allow", "deny")

def with_amount(amount: Maybe<&2, U32>, approved: Bool) -> String:
  match amount:
    case None{}: "invalid"
    case Some{+bp}: decision(bp, approved, U32.is_le(bp, 10000))

def response(args: List<String>) -> String:
  match args:
    case [_, amount, "0"]: with_amount(U32.read(amount), False{})
    case [_, amount, "1"]: with_amount(U32.read(amount), True{})
    case _: "invalid"

def main() -> IO(Unit):
  do IO<Unit>:
    args : List<String> <- IO.args()
    IO.print(response(args))
