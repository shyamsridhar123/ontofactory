# Discount authorization

## Requirements

- R1: Without manager approval, deny a discount if and only if it exceeds 1,000 basis points (10%). Exactly 1,000 is allowed.
- R2: With manager approval, allow any discount in the input domain.
- R3: For whole basis points from 0 to 10,000 inclusive and a Boolean approval flag, the Python adapter must return the compiled policy's decision, including below, at, and above 1,000.

## Executable interface

Pass two application arguments: a nonempty string of ASCII decimal digits for the basis points and exactly `0` or `1` for approval. Valid inputs produce `allow\n` or `deny\n`. Reject invalid inputs; `invalid\n` is not a decision. When forwarding raw arguments, put Bend's `--RTS` terminator before them so the runtime does not consume any as options.
