# mutation_gate

An output only satisfies this module if fake, weak, or rubber-stamp tests are exposed and destroyed immediately—proving that your test suite actually catches real breakage rather than just turning green on hollow assertions. Every surviving test must prove it would scream the instant real behavior breaks. If a broken piece of code still passes your tests unnoticed, it fails completely.
