Follow every return in the changed code. Check that each branch returns a value of the kind its callers use, and that no branch silently returns None or skips the work.
<!-- source: our failure analysis; targets: missed dropped returns -->
