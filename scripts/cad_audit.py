"""
CAD manifest, STEP integrity, and CFD/FEA mesh-prep sliver-face audit.

Checks cad/MANIFEST.json for both the baseline blade and structural derivative:
  1. Pure-Python archive, STEP, and DATA-section SHA-256 verification (--manifest-only)
  2. CadQuery/OCP geometry check: solid validity, shell/face census, bounding box,
     volume, and coordinates of tiny faces (< 0.001 mm^2) needing defeaturing before meshing.

Usage:
  python scripts/cad_audit.py --manifest-only
  python scripts/cad_audit.py --target baseline
  python scripts/cad_audit.py --target all --sliver-mm2 0.001
"""

import argparse
import hashlib
import json
import os
import sys
import tempfile
import zipfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MANIFEST_PATH = os.path.join(ROOT, "cad", "MANIFEST.json")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_manifest_hashes(entry: dict) -> tuple[bool, list[str]]:
    issues = []
    archive_path = os.path.join(ROOT, "cad", entry["archive"])
    if not os.path.isfile(archive_path):
        return False, [f"Missing archive: {archive_path}"]

    with open(archive_path, "rb") as f:
        zip_raw = f.read()

    if len(zip_raw) != entry["archive_bytes"]:
        issues.append(f"archive_bytes {len(zip_raw)} != expected {entry['archive_bytes']}")
    arch_hash = sha256_bytes(zip_raw)
    if arch_hash != entry["archive_sha256"]:
        issues.append(f"archive_sha256 {arch_hash[:12]}... != {entry['archive_sha256'][:12]}...")

    with zipfile.ZipFile(archive_path, "r") as zf:
        step_name = entry["step_file"]
        if step_name not in zf.namelist():
            return False, issues + [f"{step_name} not found inside {entry['archive']}"]
        step_raw = zf.read(step_name)

    if len(step_raw) != entry["step_bytes"]:
        issues.append(f"step_bytes {len(step_raw)} != expected {entry['step_bytes']}")
    step_hash = sha256_bytes(step_raw)
    if step_hash != entry["step_sha256"]:
        issues.append(f"step_sha256 {step_hash[:12]}... != {entry['step_sha256'][:12]}...")

    idx = step_raw.find(b"\nDATA;")
    if idx == -1:
        issues.append("Could not locate '\\nDATA;' marker in STEP file")
    else:
        data_hash = sha256_bytes(step_raw[idx:])
        if data_hash != entry["data_section_sha256"]:
            issues.append(
                f"data_section_sha256 {data_hash[:12]}... != {entry['data_section_sha256'][:12]}..."
            )

    return len(issues) == 0, issues


def audit_geometry(entry: dict, sliver_mm2: float, max_slivers: int) -> tuple[bool, dict]:
    import cadquery as cq
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_BSplineSurface, GeomAbs_Cylinder, GeomAbs_Plane

    archive_path = os.path.join(ROOT, "cad", entry["archive"])
    exp = entry["expected"]
    issues = []

    with tempfile.TemporaryDirectory() as tmpdir:
        with zipfile.ZipFile(archive_path, "r") as zf:
            step_path = zf.extract(entry["step_file"], tmpdir)
        shape = cq.importers.importStep(step_path)

    solids = shape.solids().vals()
    if len(solids) != exp["solids"]:
        issues.append(f"solids {len(solids)} != expected {exp['solids']}")
    if not solids:
        return False, {"issues": issues}

    solid = solids[0]
    valid = bool(solid.isValid())
    if valid != exp["valid"]:
        issues.append(f"valid={valid} != expected {exp['valid']}")

    shells = len(solid.Shells())
    if shells != exp["shells"]:
        issues.append(f"shells {shells} != expected {exp['shells']}")

    faces = solid.Faces()
    if len(faces) != exp["faces"]:
        issues.append(f"faces {len(faces)} != expected {exp['faces']}")

    type_counts = {"PLANE": 0, "CYLINDER": 0, "BSPLINE": 0, "OTHER": 0}
    sliver_faces = []
    sub_001_count = 0
    sub_01_count = 0

    for f in faces:
        stype = BRepAdaptor_Surface(f.wrapped).GetType()
        if stype == GeomAbs_Plane:
            type_counts["PLANE"] += 1
        elif stype == GeomAbs_Cylinder:
            type_counts["CYLINDER"] += 1
        elif stype == GeomAbs_BSplineSurface:
            type_counts["BSPLINE"] += 1
        else:
            type_counts["OTHER"] += 1

        area = float(f.Area())
        if area < 0.001:
            sub_001_count += 1
        if area < 0.01:
            sub_01_count += 1
        if area < sliver_mm2:
            c = f.Center()
            sliver_faces.append(
                {
                    "area_mm2": round(area, 6),
                    "center_mm": [round(c.x, 3), round(c.y, 3), round(c.z, 3)],
                }
            )

    for k, v in exp["face_types"].items():
        if type_counts.get(k, 0) != v:
            issues.append(f"face_types[{k}] {type_counts.get(k, 0)} != expected {v}")

    bb = solid.BoundingBox()
    tol = 0.05
    for axis, bounds in exp["bbox_mm"].items():
        lo, hi = getattr(bb, f"{axis}min"), getattr(bb, f"{axis}max")
        if abs(lo - bounds[0]) > tol or abs(hi - bounds[1]) > tol:
            issues.append(f"bbox_{axis} [{lo:.3f}, {hi:.3f}] != expected {bounds}")

    sliver_faces.sort(key=lambda item: item["area_mm2"])
    return len(issues) == 0, {
        "solids": len(solids),
        "valid": valid,
        "shells": shells,
        "faces": len(faces),
        "face_types": type_counts,
        "volume_mm3": round(float(solid.Volume()), 3),
        "faces_below_0_001_mm2": sub_001_count,
        "faces_below_0_01_mm2": sub_01_count,
        "sliver_samples": sliver_faces[:max_slivers],
        "issues": issues,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit CAD STEP archives against cad/MANIFEST.json.")
    parser.add_argument(
        "--target",
        choices=["baseline", "structural_derivative", "all"],
        default="baseline",
        help="Which CAD asset in cad/MANIFEST.json to audit",
    )
    parser.add_argument(
        "--manifest-only",
        action="store_true",
        help="Verify SHA-256 hashes and byte sizes only (no CadQuery required)",
    )
    parser.add_argument(
        "--sliver-mm2",
        type=float,
        default=0.001,
        help="Area threshold (mm^2) for reporting small faces needing defeaturing",
    )
    parser.add_argument("--max-slivers", type=int, default=10, help="Max sliver faces to list")
    args = parser.parse_args()

    with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    targets = ["baseline", "structural_derivative"] if args.target == "all" else [args.target]
    all_ok = True

    for name in targets:
        entry = manifest[name]
        print(f"=== CAD Audit: {name} ({entry['archive']}) ===")
        hash_ok, hash_issues = verify_manifest_hashes(entry)
        if hash_ok:
            print("  [PASS] Archive, STEP, and DATA-section SHA-256 hashes match MANIFEST.json")
        else:
            all_ok = False
            for iss in hash_issues:
                print(f"  [FAIL] {iss}")

        if args.manifest_only:
            continue

        try:
            geom_ok, geom = audit_geometry(entry, args.sliver_mm2, args.max_slivers)
        except ImportError:
            print("  [SKIP] cadquery not installed; install requirements.txt or use --manifest-only")
            continue

        if geom_ok:
            print(
                f"  [PASS] Geometry: {geom['solids']} valid solid, {geom['shells']} shell(s), "
                f"{geom['faces']} faces, volume={geom['volume_mm3']} mm^3"
            )
        else:
            all_ok = False
            for iss in geom["issues"]:
                print(f"  [FAIL] {iss}")

        print(
            f"  [INFO] Mesh-prep sliver faces: {geom['faces_below_0_001_mm2']} < 0.001 mm^2, "
            f"{geom['faces_below_0_01_mm2']} < 0.01 mm^2"
        )
        for sf in geom["sliver_samples"]:
            print(f"         area={sf['area_mm2']:.6f} mm^2 at (x,y,z)={sf['center_mm']}")

    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
