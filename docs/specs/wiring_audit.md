# wiring_audit

An output only satisfies this module if zero dead code, orphaned functions, or disconnected modules can quietly rot inside your OS. Every module you build must be genuinely connected to a live consumer that actually uses it, and anything dead or unwired must be exposed immediately so you either wire it for real leverage or delete it cleanly. If dead code piles up undetected, it fails completely.
