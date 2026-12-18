# daemon_pool

An output only satisfies this module if parallel work actually finishes in parallel—collecting every fast result cleanly and cutting off slow stragglers on a strict deadline so one stalled task can never freeze your whole run. Zero deadlocks, zero runaway stalls, and maximum throughput on every fan-out. If a single slow sub-task hangs the entire pipeline, it fails completely.
