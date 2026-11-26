# Intent: TOY-1 discount approval bands

Fictitious Larkspur Field Supply Co. Requirements in the requester's words.

## Requirements

- R1: A discount of 10.00% or less needs no approval.
- R2: A discount above 10.00% and up to 20.00% needs a Sales Manager.
- R3: A discount above 20.00% and up to 35.00% needs the
  Sales Director.
- R4: A discount above 35.00% is not allowed.
- R5: More discount never needs less approval.
- R6: Approver roles come from Frappe for the session user.

## Intent map

- R1 -> C1
- R2 -> C2
- R3 -> C3
- R4 -> C4
- R5 -> C5
- R6 -> T1
