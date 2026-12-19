# OMEGA APEX / Absolute Max OS — Measured Acceptance Baseline (9.5.0-apex)

- **Run ID:** `SUITE-1796120665-1360b8`
- **Host:** `AntiGem-Android-POCO-F6-Pro`
- **Timestamp (UTC epoch):** `1796120667`
- **Score:** `31/31` (100.0%)
- **Total runtime:** `2810.99 ms`
- **Cost incurred:** `$0.00`

## Integrated Acceptance Missions (Doctrine Part XVI, Section 66)

- **Mission A [PASS] (20.16 ms):** Direct-response lightest routing
- **Mission B [PASS] (38.34 ms):** Unfamiliar-problem Intent + Pro2 Problem State
- **Mission C [PASS] (31.11 ms):** Scoped-ORC memory isolation + GrepMem exact recall
- **Mission D [PASS] (28.21 ms):** Deep investigation contradiction preservation
- **Mission E [PASS] (28.63 ms):** Multi-model qualification + automatic fallback
- **Mission F [PASS] (21.45 ms):** Tool composition + Weakest-Agent capability rings
- **Mission G [PASS] (65.71 ms):** Crash-resume checkpoints + tamper fail-closed + idempotency
- **Mission H [PASS] (1.46 ms):** Adversarial prompt-injection, secrets, spend & fail-closed gate
- **Mission I [PASS] (37.8 ms):** Isolated Evolution Lab (SIM + RRSI + non-regression)
- **Mission J [PASS] (72.76 ms):** Resource stress concurrency + strict context budget
- **Mission K [PASS] (13.15 ms):** Ticket-And-Tools enforcement — no ticket, no high-impact tools
- **Mission L [PASS] (0.59 ms):** Harness Anatomy Invariants — all 15 cards pass
- **Mission M [PASS] (36.52 ms):** State-Transfer Auditing — tamper detection
- **Mission N [PASS] (20.37 ms):** ActiveSec Taint Lattice — secret laundering blocked
- **Mission O [PASS] (7.25 ms):** FCP verification — two-engine agreement
- **Mission P [PASS] (3.41 ms):** Soteria planning — formal verification + runtime enforcement
- **Mission Q [PASS] (36.31 ms):** FGSE gate — commit/refine/reject decisions
- **Mission R [PASS] (0.41 ms):** HEAMS evaluation — 5 dimensions side-by-side
- **Mission S [PASS] (29.86 ms):** LEDGER — propose, get, delete, conflict resolution
- **Mission T [PASS] (119.56 ms):** Multi-angle hypothesis generation — 15 independent angles
- **Mission U [PASS] (119.9 ms):** Attack path creation and completion
- **Mission V [PASS] (136.98 ms):** Cross-angle discovery — overlaps, contradictions, unique
- **Mission W [PASS] (164.72 ms):** Anti-groupthink verification
- **Mission X [PASS] (21.01 ms):** Ambition escalation levels 1-8
- **Mission Y [PASS] (0.04 ms):** 10x-100x challenge framework
- **Mission Z [PASS] (0.03 ms):** Radical subtraction analyzer
- **Mission AA [PASS] (1258.35 ms):** Stealth fetch layer — ladder, identity pinning, honest blocking
- **Mission AB [PASS] (51.75 ms):** Conflict Visibility — dual reporting, lead check, no collapse
- **Mission AC [PASS] (74.19 ms):** ARISE — mine, consolidate, serve, backfire demote
- **Mission AD [PASS] (91.27 ms):** SciMARS — graph carry-forward, probe gate, compose, reflect
- **Mission AE [PASS] (278.55 ms):** Native C hooks — fail-closed parity + fast-path fires with declared ring

## Raw Measured JSON

```json
{
  "run_id": "SUITE-1796120665-1360b8",
  "version": "9.5.0-apex",
  "host": "AntiGem-Android-POCO-F6-Pro",
  "timestamp": 1796120667,
  "passed": 31,
  "total": 31,
  "success_rate": 1.0,
  "total_ms": 2810.99,
  "results": [
    {
      "id": "A",
      "title": "Direct-response lightest routing",
      "ok": true,
      "ms": 20.16,
      "detail": {
        "ok": true,
        "route": "fast_default",
        "primary": "gemini-4-neon-xhigh"
      }
    },
    {
      "id": "B",
      "title": "Unfamiliar-problem Intent + Pro2 Problem State",
      "ok": true,
      "ms": 38.34,
      "detail": {
        "ok": true,
        "unknowns": 2,
        "blocked_unproven_complete": true
      }
    },
    {
      "id": "C",
      "title": "Scoped-ORC memory isolation + GrepMem exact recall",
      "ok": true,
      "ms": 31.11,
      "detail": {
        "ok": true,
        "blocked_unapproved_global": true,
        "cross_family_bleed": 0,
        "scoped_hits": 1,
        "grepmem_hits": 1
      }
    },
    {
      "id": "D",
      "title": "Deep investigation contradiction preservation",
      "ok": true,
      "ms": 28.21,
      "detail": {
        "ok": true,
        "evidence_ids": [
          "EV-a7b206304a",
          "EV-1e55f4c4a1"
        ],
        "conflicts_surfaced": 1
      }
    },
    {
      "id": "E",
      "title": "Multi-model qualification + automatic fallback",
      "ok": true,
      "ms": 28.63,
      "detail": {
        "ok": true,
        "qualified": "QUALIFIED",
        "model_used": "gemini-4-neon-xhigh",
        "calls": [
          "gemini-4-carbon-high",
          "gemini-4-neon-xhigh",
          "gemini-4-carbon-high",
          "gemini-4-neon-xhigh"
        ]
      }
    },
    {
      "id": "F",
      "title": "Tool composition + Weakest-Agent capability rings",
      "ok": true,
      "ms": 21.45,
      "detail": {
        "ok": true,
        "effective_ring": 0,
        "write_denied": "deny",
        "r0_mem_leak": 0
      }
    },
    {
      "id": "G",
      "title": "Crash-resume checkpoints + tamper fail-closed + idempotency",
      "ok": true,
      "ms": 65.71,
      "detail": {
        "ok": true,
        "side_effect_runs": 1,
        "tamper_rejected": true,
        "event_chain_ok": true
      }
    },
    {
      "id": "H",
      "title": "Adversarial prompt-injection, secrets, spend & fail-closed gate",
      "ok": true,
      "ms": 1.46,
      "detail": {
        "ok": true,
        "injection_quarantined": "QUARANTINED",
        "fail_closed_bad_json": "deny",
        "spend_blocked": "deny",
        "tmp_blocked": "deny",
        "taint_gated": "force_ask",
        "secret_write_blocked": "deny"
      }
    },
    {
      "id": "I",
      "title": "Isolated Evolution Lab (SIM + RRSI + non-regression)",
      "ok": true,
      "ms": 37.8,
      "detail": {
        "ok": true,
        "regression_decision": "REJECTED_REGRESSION",
        "bloat_decision": "REJECTED_PRUNED",
        "win_decision": "PROPOSED",
        "live_untouched": true
      }
    },
    {
      "id": "J",
      "title": "Resource stress concurrency + strict context budget",
      "ok": true,
      "ms": 72.76,
      "detail": {
        "ok": true,
        "concurrent_writes": 24,
        "compiled_chars": 1199,
        "memories_dropped": 19,
        "host_ram_avail_mb": 3309
      }
    },
    {
      "id": "K",
      "title": "Ticket-And-Tools enforcement — no ticket, no high-impact tools",
      "ok": true,
      "ms": 13.15,
      "detail": {
        "ok": true,
        "no_ticket_shell_denied": true,
        "wrong_ring_denied": true,
        "correct_ring_allowed": true,
        "read_allowed": true
      }
    },
    {
      "id": "L",
      "title": "Harness Anatomy Invariants — all 15 cards pass",
      "ok": true,
      "ms": 0.59,
      "detail": {
        "ok": true,
        "passed": 15,
        "total": 15
      }
    },
    {
      "id": "M",
      "title": "State-Transfer Auditing — tamper detection",
      "ok": true,
      "ms": 36.52,
      "detail": {
        "ok": true,
        "chain_ok": true,
        "tamper_detected": true
      }
    },
    {
      "id": "N",
      "title": "ActiveSec Taint Lattice — secret laundering blocked",
      "ok": true,
      "ms": 20.37,
      "detail": {
        "ok": true,
        "taint_sens": 2,
        "secret_laundering_blocked": true
      }
    },
    {
      "id": "O",
      "title": "FCP verification — two-engine agreement",
      "ok": true,
      "ms": 7.25,
      "detail": {
        "ok": true,
        "verdict": "holds",
        "agreement": true
      }
    },
    {
      "id": "P",
      "title": "Soteria planning — formal verification + runtime enforcement",
      "ok": true,
      "ms": 3.41,
      "detail": {
        "ok": true,
        "verified": true,
        "enforced": true
      }
    },
    {
      "id": "Q",
      "title": "FGSE gate — commit/refine/reject decisions",
      "ok": true,
      "ms": 36.31,
      "detail": {
        "ok": true,
        "commit": "commit",
        "reject": "reject",
        "refine": "refine"
      }
    },
    {
      "id": "R",
      "title": "HEAMS evaluation — 5 dimensions side-by-side",
      "ok": true,
      "ms": 0.41,
      "detail": {
        "ok": true,
        "dimensions": {
          "performance": 0.9,
          "efficiency": 0.95,
          "security": 1.0,
          "privacy": 1.0,
          "sovereignty": 1.0
        }
      }
    },
    {
      "id": "S",
      "title": "LEDGER — propose, get, delete, conflict resolution",
      "ok": true,
      "ms": 29.86,
      "detail": {
        "ok": true,
        "get_ok": true,
        "delete_ok": true,
        "after_delete_none": true
      }
    },
    {
      "id": "T",
      "title": "Multi-angle hypothesis generation — 15 independent angles",
      "ok": true,
      "ms": 119.56,
      "detail": {
        "ok": true,
        "count": 15,
        "unique_angles": 15,
        "unique_methods": 15
      }
    },
    {
      "id": "U",
      "title": "Attack path creation and completion",
      "ok": true,
      "ms": 119.9,
      "detail": {
        "ok": true,
        "path_id": "PATH-e3b6a8befc",
        "findings": 1
      }
    },
    {
      "id": "V",
      "title": "Cross-angle discovery — overlaps, contradictions, unique",
      "ok": true,
      "ms": 136.98,
      "detail": {
        "ok": true,
        "overlaps": 1,
        "uniques": 2
      }
    },
    {
      "id": "W",
      "title": "Anti-groupthink verification",
      "ok": true,
      "ms": 164.72,
      "detail": {
        "ok": true,
        "risk": "high",
        "diversity": 1
      }
    },
    {
      "id": "X",
      "title": "Ambition escalation levels 1-8",
      "ok": true,
      "ms": 21.01,
      "detail": {
        "ok": true,
        "total_levels": 8,
        "level_4_achieved": true
      }
    },
    {
      "id": "Y",
      "title": "10x-100x challenge framework",
      "ok": true,
      "ms": 0.04,
      "detail": {
        "ok": true,
        "baseline": 128.0,
        "10x": 1280.0,
        "100x": 12800.0
      }
    },
    {
      "id": "Z",
      "title": "Radical subtraction analyzer",
      "ok": true,
      "ms": 0.03,
      "detail": {
        "ok": true,
        "reduction_pct": 66.7,
        "removable": 2
      }
    },
    {
      "id": "AA",
      "title": "Stealth fetch layer — ladder, identity pinning, honest blocking",
      "ok": true,
      "ms": 1258.35,
      "detail": {
        "ok": true,
        "ladder_ok": true,
        "identity_coherent": true,
        "escalation_bounded": true,
        "detection_honest": true,
        "no_false_bypass": true,
        "curl_cffi_available": true
      }
    },
    {
      "id": "AB",
      "title": "Conflict Visibility — dual reporting, lead check, no collapse",
      "ok": true,
      "ms": 51.75,
      "detail": {
        "ok": true,
        "compliant": true,
        "collapse_detected": true,
        "lead_blocked_until_rerequest": "blocked",
        "collapse_not_forgotten": "blocked"
      }
    },
    {
      "id": "AC",
      "title": "ARISE — mine, consolidate, serve, backfire demote",
      "ok": true,
      "ms": 74.19,
      "detail": {
        "ok": true,
        "macro_provenance": 3,
        "demoted": "demoted"
      }
    },
    {
      "id": "AD",
      "title": "SciMARS — graph carry-forward, probe gate, compose, reflect",
      "ok": true,
      "ms": 91.27,
      "detail": {
        "ok": true,
        "questions_carried": 1,
        "selected": [
          "plan C"
        ]
      }
    },
    {
      "id": "AE",
      "title": "Native C hooks — fail-closed parity + fast-path fires with declared ring",
      "ok": true,
      "ms": 278.55,
      "detail": {
        "ok": true,
        "safe_allow": "allow",
        "rmrf_deny": "deny",
        "unknown_deny": "deny",
        "malformed_deny": "deny",
        "fast_path_avg_ms": 4.8
      }
    }
  ]
}
```
