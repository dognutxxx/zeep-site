"""Pack the ZEEP Pod A reference meshes into a compact binary for the dashboard 3D twin.

Source: ``zeep_a_modules.json`` published with the ZEEP Pod A design sheet (drawing
AZEEP-PA-005, 160 x 260 x 175 cm, FRP shell 4 mm). Coordinates there are centimetres:
x = width (door side is -x), y = length (foot ~0, head ~260), z = height.

Output layout (little-endian)::

    b"ZPA1" | uint32 header_len | header JSON (utf-8) | pad to 4 | blocks...

Each part block = int16 positions (x, y, z in units of 0.1 mm, i.e. cm * 100), padded to 4
bytes, followed by uint16 or uint32 triangle indices. The header lists every part's material
key, counts and byte offsets. The dashboard maps (x, y, z)cm -> (-(y-130), z, -x) / 100 m.

Usage::

    python tools/build_zeep_asset.py <zeep_a_modules.json> [assets/zeep_pod_a.bin]
"""

from __future__ import annotations

import json
import struct
import sys
from pathlib import Path

SHELL_MODULES = {"B1", "B2", "H1", "D1", "W1", "F1", "T1"}
BASE_MODULES = {"SK1", "SK2", "BP"}
# Interior fittings that are visible from the cabin (service-bay equipment is hidden behind walls).
INTERIOR_SKIP_PREFIX = ("EQ-", "ER-")
INTERIOR_KEEP_IDS = {"EQ-FOOT"}  # foot cabinet sits in the cabin, visible through the foot glass
INTERIOR_SKIP_IDS = {"IN-RK", "IN-TB", "IN-ACC", "IN-DS"}
FIN_TO_MAT = {
    "trim": "trim",
    "alc": "liner",
    "alc2": "headboard",
    "metal": "metal",
    "dark": "dark",
    "light": "light",
}


def fix_winding(v: list[float], f: list[int], nfix: dict | None) -> tuple[list[int], int]:
    """Re-orient triangles whose winding disagrees with the reviewed vertex normals.

    The source shell meshes carry flipped triangles (``shell_normals``: 'flipped' per module).
    Rendered double-sided, a flipped triangle seen from outside is shaded as a back face and
    shows up as a dark speck. Vertex normals = area-weighted face normals with the reviewed
    ``nfix`` overrides; a triangle whose geometric normal points against the mean of its three
    vertex normals gets two indices swapped.
    """
    import numpy as np

    P = np.asarray(v, dtype=np.float64).reshape(-1, 3)
    F = np.asarray(f, dtype=np.int64).reshape(-1, 3)
    fn = np.cross(P[F[:, 1]] - P[F[:, 0]], P[F[:, 2]] - P[F[:, 0]])
    vn = np.zeros_like(P)
    for k in range(3):
        np.add.at(vn, F[:, k], fn)
    if nfix and nfix.get("i"):
        vn[np.asarray(nfix["i"])] = np.asarray(nfix["n"], dtype=np.float64).reshape(-1, 3)
    vn /= np.maximum(np.linalg.norm(vn, axis=1, keepdims=True), 1e-12)
    mean_vn = vn[F[:, 0]] + vn[F[:, 1]] + vn[F[:, 2]]
    bad = np.einsum("ij,ij->i", fn, mean_vn) < 0
    F[bad] = F[bad][:, [0, 2, 1]]
    # Drop zero-area slivers (thousands per module): they carry no surface but get garbage shading.
    area2 = np.linalg.norm(fn, axis=1)
    F = F[area2 > 2e-4]
    return F.reshape(-1).tolist(), int(bad.sum())


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    src = Path(sys.argv[1])
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).resolve().parent.parent / "assets" / "zeep_pod_a.bin"
    d = json.loads(src.read_text(encoding="utf-8"))

    parts: list[tuple[str, str, list[float], list[int], str | None, dict | None]] = []

    def add(name: str, mat: str, v: list[float], f: list[int], color: str | None = None, nfix: dict | None = None) -> None:
        if v and f:
            parts.append((name, mat, v, f, color, nfix))

    for m in d["modules"]:
        if m["id"] in SHELL_MODULES:
            # nfix = reviewed per-vertex normals that cure the flipped-triangle "blotch" (shell_normals, 15 Nov 2026)
            faces, flipped = fix_winding(m["v"], m["f"], m.get("nfix"))
            print(f"  {m['id']}: re-oriented {flipped} flipped triangles")
            add(m["id"], "shell", m["v"], faces, nfix=m.get("nfix"))
        elif m["id"] in BASE_MODULES:
            add(m["id"], "base", m["v"], m["f"])

    # Door leaf (eyelid door, decision r6n) replaces the older door glass in d["glass"].
    for p in d.get("door_r6n", {}).get("parts", []):
        pid = p["id"]
        if pid == "DR-02":  # PDLC privacy film: off (clear) by default in the reference viewer
            continue
        mat = "door_glass" if pid == "DR-01" else "door_part"
        add(pid, mat, p.get("v", []), p.get("f", []), p.get("col"))
    for g in d["glass"]:
        if g["owner"] != "D1":
            add(f"GLASS-{g['owner']}", "glass", g["v"], g["f"])

    for r in d["rims"]:
        style = r.get("style") or "frame"
        add(f"RIM-{r['owner']}-{style}", "gasket" if style == "gasket" else "rim", r["v"], r["f"])

    for ln in d["liners"]:
        add(f"LINER-{ln['owner']}", "liner", ln["v"], ln["f"])

    rh = d.get("rear_hatch") or {}
    add("HATCH-R", "shell", rh.get("v", []), rh.get("f", []))
    add("HATCH-R-liner", "liner", rh.get("lv", []), rh.get("lf", []))
    add("HATCH-R-gasket", "gasket", rh.get("gv", []), rh.get("gf", []))

    logo = d.get("logo") or {}
    add("LOGO", "logo", logo.get("v", []), logo.get("f", []))

    for det in d.get("details", []):
        add(f"DET-{det['owner']}-{det['kind']}", "light" if det["kind"] == "power-blue" else "dark", det["v"], det["f"])

    for it in d["interior"]:
        iid = it.get("id", "")
        if "v" not in it or iid in INTERIOR_SKIP_IDS:
            continue
        if iid.startswith(INTERIOR_SKIP_PREFIX) and iid not in INTERIOR_KEEP_IDS:
            continue
        add(iid, FIN_TO_MAT.get(it.get("fin", ""), "trim"), it["v"], it["f"])

    header_parts = []
    blobs: list[bytes] = []
    offset = 0
    def pad4(b: bytes) -> bytes:
        return b + b"\0" * ((4 - len(b) % 4) % 4)

    for name, mat, v, f, color, nfix in parts:
        nv = len(v) // 3
        q = [max(-32768, min(32767, round(x * 100))) for x in v]
        pos = pad4(struct.pack(f"<{len(q)}h", *q))
        i32 = nv > 65535
        idx = pad4(struct.pack(f"<{len(f)}{'I' if i32 else 'H'}", *f))
        entry = {
            "name": name, "mat": mat, "color": color,
            "nv": nv, "ni": len(f), "i32": i32,
            "pos": offset, "idx": offset + len(pos),
        }
        blob = pos + idx
        if nfix and nfix.get("i"):
            fi = pad4(struct.pack(f"<{len(nfix['i'])}{'I' if i32 else 'H'}", *nfix["i"]))
            fn = pad4(struct.pack(f"<{len(nfix['n'])}b", *[max(-127, min(127, round(c * 127))) for c in nfix["n"]]))
            entry.update({"nfix": len(nfix["i"]), "nfix_i": offset + len(blob), "nfix_n": offset + len(blob) + len(fi)})
            blob += fi + fn
        header_parts.append(entry)
        blobs.append(blob)
        offset += len(blob)

    header = json.dumps({
        "source": "ZEEP Pod A (AZEEP-PA-005) zeep_a_modules.json",
        "units": "cm*100 int16; map (x,y,z) -> (-(y-130), z, -x)/100 m",
        "parts": header_parts,
        # fibre-optic star ceiling points (cm), same frame as the meshes
        "stars": [[round(c, 1) for c in s] for s in d.get("stars", [])],
    }, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    hdr = b"ZPA1" + struct.pack("<I", len(header)) + header
    hdr += b"\0" * ((4 - len(hdr) % 4) % 4)

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(hdr + b"".join(blobs))
    tris = sum(len(p[3]) // 3 for p in parts)
    print(f"wrote {out} ({out.stat().st_size / 1e6:.2f} MB, {len(parts)} parts, {tris} triangles)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
