# OMEGA APEX / Absolute Max OS — Measured Acceptance Baseline (9.5.0-apex)

- **Run ID:** `SUITE-1796116970-a13d43`
- **Host:** `AntiGem-Android-POCO-F6-Pro`
- **Timestamp (UTC epoch):** `1796116971`
- **Score:** `27/27` (100.0%)
- **Total runtime:** `1024.55 ms`
- **Cost incurred:** `$0.00`

## Integrated Acceptance Missions (Doctrine Part XVI, Section 66)

- **Mission A [PASS] (11.68 ms):** Direct-response lightest routing
- **Mission B [PASS] (28.11 ms):** Unfamiliar-problem Intent + Pro2 Problem State
- **Mission C [PASS] (24.18 ms):** Scoped-ORC memory isolation + GrepMem exact recall
- **Mission D [PASS] (16.6 ms):** Deep investigation contradiction preservation
- **Mission E [PASS] (18.19 ms):** Multi-model qualification + automatic fallback
- **Mission F [PASS] (16.52 ms):** Tool composition + Weakest-Agent capability rings
- **Mission G [PASS] (58.96 ms):** Crash-resume checkpoints + tamper fail-closed + idempotency
- **Mission H [PASS] (1.6 ms):** Adversarial prompt-injection, secrets, spend & fail-closed gate
- **Mission I [PASS] (39.06 ms):** Isolated Evolution Lab (SIM + RRSI + non-regression)
- **Mission J [PASS] (59.05 ms):** Resource stress concurrency + strict context budget
- **Mission K [PASS] (15.78 ms):** Ticket-And-Tools enforcement — no ticket, no high-impact tools
- **Mission L [PASS] (0.32 ms):** Harness Anatomy Invariants — all 15 cards pass
- **Mission M [PASS] (30.18 ms):** State-Transfer Auditing — tamper detection
- **Mission N [PASS] (11.64 ms):** ActiveSec Taint Lattice — secret laundering blocked
- **Mission O [PASS] (2.57 ms):** FCP verification — two-engine agreement
- **Mission P [PASS] (0.15 ms):** Soteria planning — formal verification + runtime enforcement
- **Mission Q [PASS] (18.59 ms):** FGSE gate — commit/refine/reject decisions
- **Mission R [PASS] (0.18 ms):** HEAMS evaluation — 5 dimensions side-by-side
- **Mission S [PASS] (15.29 ms):** LEDGER — propose, get, delete, conflict resolution
- **Mission T [PASS] (95.22 ms):** Multi-angle hypothesis generation — 15 independent angles
- **Mission U [PASS] (96.83 ms):** Attack path creation and completion
- **Mission V [PASS] (88.33 ms):** Cross-angle discovery — overlaps, contradictions, unique
- **Mission W [PASS] (109.57 ms):** Anti-groupthink verification
- **Mission X [PASS] (8.59 ms):** Ambition escalation levels 1-8
- **Mission Y [PASS] (0.02 ms):** 10x-100x challenge framework
- **Mission Z [PASS] (0.02 ms):** Radical subtraction analyzer
- **Mission AA [PASS] (256.57 ms):** Stealth fetch layer — ladder, identity pinning, honest blocking

## Raw Measured JSON

```json
{
  "run_id": "SUITE-1796116970-a13d43",
  "version": "9.5.0-apex",
  "host": "AntiGem-Android-POCO-F6-Pro",
  "timestamp": 1796116971,
  "passed": 27,
  "total": 27,
  "success_rate": 1.0,
  "total_ms": 1024.55,
  "results": [
    {
      "id": "A",
      "title": "Direct-response lightest routing",
      "ok": true,
      "ms": 11.68,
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
      "ms": 28.11,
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
      "ms": 24.18,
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
      "ms": 16.6,
      "detail": {
        "ok": true,
        "evidence_ids": [
          "EV-9baf65bc42",
          "EV-df6a9f27c1"
        ],
        "conflicts_surfaced": 1
      }
    },
    {
      "id": "E",
      "title": "Multi-model qualification + automatic fallback",
      "ok": true,
      "ms": 18.19,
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
      "ms": 16.52,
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
      "ms": 58.96,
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
      "ms": 1.6,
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
      "ms": 39.06,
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
      "ms": 59.05,
      "detail": {
        "ok": true,
        "concurrent_writes": 24,
        "compiled_chars": 1199,
        "memories_dropped": 19,
        "host_ram_avail_mb": 3525
      }
    },
    {
      "id": "K",
      "title": "Ticket-And-Tools enforcement — no ticket, no high-impact tools",
      "ok": true,
      "ms": 15.78,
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
      "ms": 0.32,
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
      "ms": 30.18,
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
      "ms": 11.64,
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
      "ms": 2.57,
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
      "ms": 0.15,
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
      "ms": 18.59,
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
      "ms": 0.18,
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
      "ms": 15.29,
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
      "ms": 95.22,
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
      "ms": 96.83,
      "detail": {
        "ok": true,
        "path_id": "PATH-855b960ba2",
        "findings": 1
      }
    },
    {
      "id": "V",
      "title": "Cross-angle discovery — overlaps, contradictions, unique",
      "ok": true,
      "ms": 88.33,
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
      "ms": 109.57,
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
      "ms": 8.59,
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
      "ms": 0.02,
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
      "ms": 0.02,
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
      "ms": 256.57,
      "detail": {
        "ok": true,
        "ladder_ok": true,
        "identity_coherent": true,
        "escalation_bounded": true,
        "detection_honest": true,
        "no_false_bypass": true,
        "curl_cffi_available": false
      }
    }
  ]
}
```
