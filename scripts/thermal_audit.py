"""
Thermal and cooling-margin audit for the HPT rotor blade design data.

Reads data/design_basis.json, data/cooling_design.json, and
design/sensitivity/hole_removal_sensitivity.json to verify:
  - Peak local and bulk metal temperatures against design limits
  - Film-row backflow margins across all spanwise stations
  - Trailing-edge bleed-slot Mach number (choked/transonic check)
  - Leading-edge impingement jet Reynolds number against correlation bounds
"""

import argparse
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
JET_RE_CORR_RANGE = (3000.0, 15000.0)


def load_json(rel_path: str) -> dict:
    path = os.path.join(ROOT, rel_path)
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def run_audit() -> dict:
    basis = load_json(os.path.join("data", "design_basis.json"))
    cooling = load_json(os.path.join("data", "cooling_design.json"))
    hole_sens = load_json(os.path.join("design", "sensitivity", "hole_removal_sensitivity.json"))

    limits = basis["limits"]
    t_local_lim = limits["T_metal_max_local_K"]
    t_bulk_lim = limits["T_metal_bulk_max_K"]
    cool_target = limits["coolant_budget_target_pct"]
    bf_min = limits["backflow_margin_min"]

    summary = cooling["summary"]
    violations = []
    warnings = []
    station_rows = []

    for st in summary["stations"]:
        r_mm = st["r_mm"]
        t_max = st["T_max"]
        t_bulk = st["T_bulk"]
        m_slot = st["M_slot"]
        re_jet = st["Re_jet"]
        min_row = min(st["rows"], key=lambda row: row["margin"])
        flags = []

        if t_max > t_local_lim:
            msg = f"r={r_mm:.1f} mm: T_max {t_max:.1f} K > limit {t_local_lim:.1f} K"
            violations.append(msg)
            flags.append("OVER_T_LOCAL")
        if t_bulk > t_bulk_lim:
            msg = f"r={r_mm:.1f} mm: T_bulk {t_bulk:.1f} K > limit {t_bulk_lim:.1f} K"
            violations.append(msg)
            flags.append("OVER_T_BULK")
        if min_row["margin"] < bf_min:
            msg = (
                f"r={r_mm:.1f} mm ({min_row['name']}): backflow margin "
                f"{min_row['margin']:.3f} < {bf_min:.2f}"
            )
            violations.append(msg)
            flags.append("LOW_BACKFLOW")
        if m_slot >= 1.0:
            warnings.append(f"r={r_mm:.1f} mm: TE slot transonic/choked (M_slot={m_slot:.3f})")
            flags.append("CHOKED_SLOT")
        if not (JET_RE_CORR_RANGE[0] <= re_jet <= JET_RE_CORR_RANGE[1]):
            warnings.append(
                f"r={r_mm:.1f} mm: Re_jet={re_jet:.0f} outside "
                f"{JET_RE_CORR_RANGE[0]:.0f}-{JET_RE_CORR_RANGE[1]:.0f} correlation range"
            )
            flags.append("RE_JET_OOR")

        station_rows.append(
            {
                "r_mm": r_mm,
                "T_max_K": round(t_max, 2),
                "local_margin_K": round(t_local_lim - t_max, 2),
                "T_bulk_K": round(t_bulk, 2),
                "bulk_margin_K": round(t_bulk_lim - t_bulk, 2),
                "min_backflow_margin": round(min_row["margin"], 4),
                "min_backflow_row": min_row["name"],
                "M_slot": round(m_slot, 4),
                "Re_jet": round(re_jet, 1),
                "flags": flags,
            }
        )

    c94 = hole_sens["as_designed_94holes"]
    c91 = hole_sens["filtered_91holes"]
    if c91["T_max_blade"] > t_local_lim:
        violations.append(
            f"91-hole baseline T_max_blade {c91['T_max_blade']:.1f} K > {t_local_lim:.1f} K"
        )
    if c91["coolant_pct_core"] > cool_target:
        warnings.append(
            f"91-hole coolant {c91['coolant_pct_core']:.2f}% exceeds {cool_target:.2f}% target"
        )

    return {
        "limits": limits,
        "models": {
            "94_hole": {
                "coolant_pct_core": round(c94["coolant_pct_core"], 3),
                "T_max_blade_K": round(c94["T_max_blade"], 2),
                "local_margin_K": round(t_local_lim - c94["T_max_blade"], 2),
                "T_bulk_mean_K": round(c94["T_bulk_mean"], 2),
            },
            "91_hole": {
                "coolant_pct_core": round(c91["coolant_pct_core"], 3),
                "T_max_blade_K": round(c91["T_max_blade"], 2),
                "local_margin_K": round(t_local_lim - c91["T_max_blade"], 2),
                "T_bulk_mean_K": round(c91["T_bulk_mean"], 2),
            },
        },
        "stations": station_rows,
        "violations": violations,
        "warnings": warnings,
    }


def print_report(report: dict) -> None:
    lim = report["limits"]
    m94 = report["models"]["94_hole"]
    m91 = report["models"]["91_hole"]

    print("=== HPT Blade Thermal & Cooling Margin Audit ===")
    print(
        f"Limits: T_local <= {lim['T_metal_max_local_K']:.1f} K | "
        f"T_bulk <= {lim['T_metal_bulk_max_K']:.1f} K | "
        f"Backflow margin >= {lim['backflow_margin_min']:.2f} | "
        f"Coolant target <= {lim['coolant_budget_target_pct']:.1f}%"
    )
    print(
        f"94-hole model: T_max={m94['T_max_blade_K']:.1f} K "
        f"(margin {m94['local_margin_K']:+.1f} K), "
        f"T_bulk={m94['T_bulk_mean_K']:.1f} K, coolant={m94['coolant_pct_core']:.2f}%"
    )
    print(
        f"91-hole model: T_max={m91['T_max_blade_K']:.1f} K "
        f"(margin {m91['local_margin_K']:+.1f} K), "
        f"T_bulk={m91['T_bulk_mean_K']:.1f} K, coolant={m91['coolant_pct_core']:.2f}%"
    )
    print("\nSpanwise stations (94-hole detailed profile):")
    print("  r(mm)   T_max(K)  Margin(K)  T_bulk(K)  BF_min(row)      M_slot   Re_jet   Flags")
    for s in report["stations"]:
        bf_str = f"{s['min_backflow_margin']:.3f} ({s['min_backflow_row']})"
        flags_str = ", ".join(s["flags"]) if s["flags"] else "OK"
        print(
            f"  {s['r_mm']:5.1f}   {s['T_max_K']:8.2f}  {s['local_margin_K']:+9.2f}  "
            f"{s['T_bulk_K']:9.2f}  {bf_str:15s}  {s['M_slot']:6.3f}  "
            f"{s['Re_jet']:7.0f}  {flags_str}"
        )

    print(f"\nViolations: {len(report['violations'])} | Warnings: {len(report['warnings'])}")
    for v in report["violations"]:
        print(f"  [FAIL] {v}")
    for w in report["warnings"]:
        print(f"  [WARN] {w}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit HPT blade thermal & cooling margins.")
    parser.add_argument("--json", action="store_true", help="Print JSON output instead of table")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero on warnings too")
    args = parser.parse_args()

    report = run_audit()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print_report(report)

    if report["violations"] or (args.strict and report["warnings"]):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
