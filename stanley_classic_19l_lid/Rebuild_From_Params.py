"""
Parametric FreeCAD Builder for Stanley Classic Legendary (1.9L / 2.0 QT) Two-Piece Lid Assembly
Target Generation: Post-2002 Classic (10-07934 / 10-01289), Stopper OEM 10-08920 style + 75x80mm Cup
All key dimensions are read directly from the document's `Params` (App::VarSet).
Edit values in `Params` inside FreeCAD and re-run this script to regenerate parts & export STLs.
"""

import os
import math
import FreeCAD
import Part
import Mesh
import MeshPart


def _p(params, name):
    val = getattr(params, name)
    return float(val.Value) if hasattr(val, "Value") else float(val)


def make_thread_solid(
    r_root,
    r_crest,
    pitch,
    z_start,
    z_end,
    crest_w,
    flank_deg=45.0,
    overlap=0.35,
    starts=1,
    is_female=False,
):
    """Build a watertight trapezoidal helical thread solid with 45-deg Higbee fade ends."""
    length = z_end - z_start
    total_h = length + 2.0 * pitch
    helix_z0 = z_start - pitch

    if not is_female:
        r_base = r_root - overlap
        r_tip = r_crest
        radial_h = r_tip - r_base
    else:
        r_base = r_root + overlap
        r_tip = r_crest
        radial_h = r_base - r_tip

    tan_a = math.tan(math.radians(flank_deg))
    dz_flank = radial_h / tan_a
    max_dz_flank = max(0.20, (0.92 * pitch - crest_w) * 0.5)
    if dz_flank > max_dz_flank:
        dz_flank = max_dz_flank

    half_c = crest_w * 0.5
    half_b = half_c + dz_flank

    p1 = FreeCAD.Vector(r_base, 0, helix_z0 - half_b)
    p2 = FreeCAD.Vector(r_tip, 0, helix_z0 - half_c)
    p3 = FreeCAD.Vector(r_tip, 0, helix_z0 + half_c)
    p4 = FreeCAD.Vector(r_base, 0, helix_z0 + half_b)
    prof_wire = Part.makePolygon([p1, p2, p3, p4, p1])

    fade = min(2.0, length * 0.15)
    if not is_female:
        e1 = FreeCAD.Vector(r_base - 0.5, 0, z_start)
        e2 = FreeCAD.Vector(r_root, 0, z_start)
        e3 = FreeCAD.Vector(r_crest + 0.25, 0, z_start + fade)
        e4 = FreeCAD.Vector(r_crest + 0.25, 0, z_end - fade)
        e5 = FreeCAD.Vector(r_root, 0, z_end)
        e6 = FreeCAD.Vector(r_base - 0.5, 0, z_end)
    else:
        e1 = FreeCAD.Vector(r_base + 0.5, 0, z_start)
        e2 = FreeCAD.Vector(r_root, 0, z_start)
        e3 = FreeCAD.Vector(r_crest - 0.25, 0, z_start + fade)
        e4 = FreeCAD.Vector(r_crest - 0.25, 0, z_end - fade)
        e5 = FreeCAD.Vector(r_root, 0, z_end)
        e6 = FreeCAD.Vector(r_base + 0.5, 0, z_end)

    env_wire = Part.makePolygon([e1, e2, e3, e4, e5, e6, e1])
    env_solid = Part.Face(env_wire).revolve(
        FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 360
    )

    lead = pitch * starts
    solids = []
    for s in range(starts):
        helix = Part.makeHelix(lead, total_h, r_base, 0, False)
        helix.translate(FreeCAD.Vector(0, 0, helix_z0))
        ang = 360.0 * s / starts
        w = prof_wire.copy()
        if ang != 0:
            helix.rotate(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), ang)
            w.rotate(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), ang)
        pipe = Part.Wire(helix).makePipeShell([w], True, True)
        solids.append(pipe.common(env_solid))

    res = solids[0]
    for s in solids[1:]:
        res = res.fuse(s)
    return res


def build_inner_stopper(params):
    """Build 10-08920 style pour-through threaded stopper (53.0 x 52.0 x 65.0 mm)."""
    clr = _p(params, "ThreadRadialClearance")
    flank_deg = _p(params, "ThreadFlankAngle")

    r_th_maj = _p(params, "NeckInnerThreadMajorID") * 0.5 - clr
    r_th_min = _p(params, "NeckInnerThreadMinorID") * 0.5 - clr
    pitch = _p(params, "NeckInnerThreadPitch")
    starts = int(_p(params, "NeckInnerThreadStarts"))
    crest_w = _p(params, "StopperThreadCrestWidth")

    h_total = _p(params, "StopperTotalHeight")
    r_flange = _p(params, "StopperFlangeOD") * 0.5
    r_wing = _p(params, "StopperGripMaxWidth") * 0.5
    h_grip = _p(params, "StopperGripHeight")
    z_flange_top = h_total - h_grip + 4.0  # 52.0 mm when h_total=65, h_grip=17
    z_flange_bot = z_flange_top - 4.0      # 48.0 mm
    z_taper_bot = z_flange_bot - (r_flange - r_th_min)  # ~45.3 mm (45-deg bevel)

    z_th_start = _p(params, "StopperThreadStartZ")
    z_th_end = z_th_start + _p(params, "StopperThreadLength")

    r_oring = _p(params, "ORingGrooveDia") * 0.5
    z_or_bot = _p(params, "ORingGrooveBottomZ")
    h_or_seat = _p(params, "ORingGrooveSeatH")
    z_or_mid = z_or_bot + h_or_seat
    z_or_top = z_or_mid + (r_th_min - r_oring)  # 45-deg support-free upper O-ring lip

    # Revolved body profile in XZ plane
    z_waist_bot = z_flange_top
    z_waist_in = z_waist_bot + 1.0
    z_waist_out = z_waist_bot + 2.2
    z_waist_top = z_waist_bot + 3.4
    r_waist = r_flange - 1.2
    z_top_bevel = h_total - 1.5
    r_top_flat = r_flange - 1.5

    pts = [
        FreeCAD.Vector(0.0, 0, 0.0),
        FreeCAD.Vector(r_th_min - 2.0, 0, 0.0),
        FreeCAD.Vector(r_th_min, 0, 2.0),
        FreeCAD.Vector(r_th_min, 0, z_or_bot),
        FreeCAD.Vector(r_oring, 0, z_or_bot),
        FreeCAD.Vector(r_oring, 0, z_or_mid),
        FreeCAD.Vector(r_th_min, 0, z_or_top),
        FreeCAD.Vector(r_th_min, 0, z_taper_bot),
        FreeCAD.Vector(r_flange, 0, z_flange_bot),
        FreeCAD.Vector(r_flange, 0, z_waist_bot),
        FreeCAD.Vector(r_waist, 0, z_waist_in),
        FreeCAD.Vector(r_waist, 0, z_waist_out),
        FreeCAD.Vector(r_flange, 0, z_waist_top),
        FreeCAD.Vector(r_flange, 0, z_top_bevel),
        FreeCAD.Vector(r_top_flat, 0, h_total),
        FreeCAD.Vector(0.0, 0, h_total),
        FreeCAD.Vector(0.0, 0, 0.0),
    ]
    core = Part.Face(Part.makePolygon(pts)).revolve(
        FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 360
    )
    # Rotate cylinder seam away from 0 deg before thread fuse
    core.rotate(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 37.0)

    # Helical male thread
    thread = make_thread_solid(
        r_th_min,
        r_th_maj,
        pitch,
        z_th_start,
        z_th_end,
        crest_w,
        flank_deg=flank_deg,
        overlap=0.35,
        starts=starts,
        is_female=False,
    )
    body = core.fuse(thread).removeSplitter()

    # Ergonomic 53.0 mm grip wings along X axis (pours align with X)
    if r_wing > r_flange:
        wing_w_y = 14.0
        wing_pts = [
            FreeCAD.Vector(r_flange - 2.0, 0, z_waist_top - 0.8),
            FreeCAD.Vector(r_wing, 0, z_waist_top + 0.4),
            FreeCAD.Vector(r_wing, 0, z_top_bevel),
            FreeCAD.Vector(r_top_flat, 0, h_total),
            FreeCAD.Vector(r_flange - 2.0, 0, h_total),
            FreeCAD.Vector(r_flange - 2.0, 0, z_waist_top - 0.8),
        ]
        wf = Part.Face(Part.makePolygon(wing_pts))
        w_pos = wf.extrude(FreeCAD.Vector(0, wing_w_y, 0))
        w_pos.translate(FreeCAD.Vector(0, -wing_w_y * 0.5, 0))
        # Taper side edges smoothly by intersecting with bounding cylinder of radius r_wing
        wing_cyl = Part.makeCylinder(r_wing, h_total - z_waist_top + 2.0, FreeCAD.Vector(0, 0, z_waist_top - 1.0))
        w_pos = w_pos.common(wing_cyl)
        w_neg = w_pos.copy()
        w_neg.rotate(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 180.0)
        body = body.fuse(w_pos).fuse(w_neg)

    # Cutters: 1) Dual 180-deg pour-through channels (+X and -X), 2) Finger flutes, 3) Recessed pour arrows
    cutters = []

    slot_w = _p(params, "PourSlotWidth")
    slot_d = _p(params, "PourSlotDepth")
    slot_zb = _p(params, "PourSlotBottomZ")
    slot_zt = _p(params, "PourSlotTopZ")
    r_slot_in = r_th_min - slot_d
    r_slot_out = r_th_maj + 0.55  # Clears thread crest (24.75 -> 25.30) while staying inside flange lip (26.0)
    ramp_h = r_slot_out - r_slot_in

    sp1 = FreeCAD.Vector(r_slot_in, 0, slot_zb + 3.2)
    sp2 = FreeCAD.Vector(r_slot_out, 0, slot_zb)
    sp3 = FreeCAD.Vector(r_slot_out, 0, slot_zt)
    sp4 = FreeCAD.Vector(r_slot_in, 0, slot_zt - ramp_h)
    slot_face = Part.Face(Part.makePolygon([sp1, sp2, sp3, sp4, sp1]))
    slot_pos = slot_face.extrude(FreeCAD.Vector(0, slot_w, 0))
    slot_pos.translate(FreeCAD.Vector(0, -slot_w * 0.5, 0))
    slot_neg = slot_pos.copy()
    slot_neg.rotate(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 180.0)
    cutters.extend([slot_pos, slot_neg])

    # Tactile vertical grip flutes on non-wing quadrants (single revolved solid per flute)
    flute_angles = [30, 50, 70, 90, 110, 130, 150, 210, 230, 250, 270, 290, 310, 330]
    flute_r = 1.25
    flute_z0 = z_waist_top + 0.5
    flute_z1 = h_total + 1.0
    f_pts = [
        FreeCAD.Vector(0.0, 0, flute_z0),
        FreeCAD.Vector(0.25, 0, flute_z0),
        FreeCAD.Vector(flute_r, 0, flute_z0 + 1.2),
        FreeCAD.Vector(flute_r, 0, flute_z1),
        FreeCAD.Vector(0.0, 0, flute_z1),
        FreeCAD.Vector(0.0, 0, flute_z0),
    ]
    flute_proto = Part.Face(Part.makePolygon(f_pts)).revolve(
        FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 360
    )
    for ang in flute_angles:
        rad = math.radians(ang)
        cx = (r_flange + 0.35) * math.cos(rad)
        cy = (r_flange + 0.35) * math.sin(rad)
        f_copy = flute_proto.copy()
        f_copy.translate(FreeCAD.Vector(cx, cy, 0.0))
        cutters.append(f_copy)

    # Recessed directional POUR arrows on top face pointing toward +X and -X
    arrow_depth = 0.8
    arrow_z = h_total - arrow_depth
    a_pts = [
        FreeCAD.Vector(9.0, -3.2, arrow_z),
        FreeCAD.Vector(16.0, -3.2, arrow_z),
        FreeCAD.Vector(16.0, -5.5, arrow_z),
        FreeCAD.Vector(22.0, 0.0, arrow_z),
        FreeCAD.Vector(16.0, 5.5, arrow_z),
        FreeCAD.Vector(16.0, 3.2, arrow_z),
        FreeCAD.Vector(9.0, 3.2, arrow_z),
        FreeCAD.Vector(9.0, -3.2, arrow_z),
    ]
    a_pos = Part.Face(Part.makePolygon(a_pts)).extrude(FreeCAD.Vector(0, 0, arrow_depth + 1.0))
    a_neg = a_pos.copy()
    a_neg.rotate(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 180.0)
    cutters.extend([a_pos, a_neg])

    stopper = body.cut(Part.makeCompound(cutters))
    return stopper


def build_outer_cup(params):
    """Build 75 x 75 x 80 mm insulated drinking cup (~236 mL / 8 oz) with internal coarse threads."""
    clr = _p(params, "ThreadRadialClearance")
    flank_deg = _p(params, "ThreadFlankAngle")

    r_out = _p(params, "CupOuterOD") * 0.5         # 37.50 mm
    h_tot = _p(params, "CupTotalHeight")           # 80.00 mm
    r_in_main = _p(params, "CupInnerMainID") * 0.5 # 32.00 mm
    t_base = _p(params, "CupBaseThickness")        # 5.50 mm

    r_th_maj = _p(params, "ShoulderOuterThreadMajorOD") * 0.5 + clr  # 34.85 mm (root inside cup)
    r_th_min = _p(params, "ShoulderOuterThreadMinorOD") * 0.5 + clr  # 33.45 mm (crest inward)
    pitch = _p(params, "ShoulderOuterThreadPitch")
    starts = int(_p(params, "ShoulderOuterThreadStarts"))
    crest_w = _p(params, "CupThreadCrestWidth")
    rim_off = _p(params, "CupThreadRimOffset")     # 5.00 mm
    th_len = _p(params, "CupThreadZoneLength")     # 18.00 mm

    z_th_end = h_tot - rim_off                     # 75.00 mm
    z_th_start = z_th_end - th_len                 # 57.00 mm
    z_step_top = z_th_start - 1.0                  # 56.00 mm
    z_step_bot = z_step_top - (r_th_maj - r_in_main)  # 45-deg internal flare (~53.15 mm)

    # Revolved cup shell in XZ plane
    pts = [
        FreeCAD.Vector(0.0, 0, 0.0),
        FreeCAD.Vector(r_out - 2.0, 0, 0.0),
        FreeCAD.Vector(r_out, 0, 2.0),
        FreeCAD.Vector(r_out, 0, h_tot - 3.5),
        FreeCAD.Vector(r_out - 0.8, 0, h_tot - 0.8),
        FreeCAD.Vector(r_out - 1.6, 0, h_tot),
        FreeCAD.Vector(r_th_maj + 0.7, 0, h_tot),
        FreeCAD.Vector(r_th_maj, 0, h_tot - 1.2),
        FreeCAD.Vector(r_th_maj, 0, z_step_top),
        FreeCAD.Vector(r_in_main, 0, z_step_bot),
        FreeCAD.Vector(r_in_main, 0, t_base + 1.5),
        FreeCAD.Vector(r_in_main - 1.5, 0, t_base),
        FreeCAD.Vector(0.0, 0, t_base),
        FreeCAD.Vector(0.0, 0, 0.0),
    ]
    shell = Part.Face(Part.makePolygon(pts)).revolve(
        FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 360
    )
    shell.rotate(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 37.0)

    # Internal female thread
    thread = make_thread_solid(
        r_th_maj,
        r_th_min,
        pitch,
        z_th_start,
        z_th_end,
        crest_w,
        flank_deg=flank_deg,
        overlap=0.35,
        starts=starts,
        is_female=True,
    )
    cup = shell.fuse(thread)

    # External grip flutes below the thread skirt (Z = 8 to 48 mm)
    n_ribs = int(_p(params, "CupGripRibCount"))
    if n_ribs > 0:
        flute_r = 1.40
        flute_z0 = 8.0
        flute_z1 = z_step_bot - 4.0
        f_pts = [
            FreeCAD.Vector(0.0, 0, flute_z0),
            FreeCAD.Vector(0.30, 0, flute_z0),
            FreeCAD.Vector(flute_r, 0, flute_z0 + 1.5),
            FreeCAD.Vector(flute_r, 0, flute_z1 - 1.5),
            FreeCAD.Vector(0.30, 0, flute_z1),
            FreeCAD.Vector(0.0, 0, flute_z1),
            FreeCAD.Vector(0.0, 0, flute_z0),
        ]
        flute_proto = Part.Face(Part.makePolygon(f_pts)).revolve(
            FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 360
        )
        flutes = []
        for i in range(n_ribs):
            ang = 360.0 * i / n_ribs
            rad = math.radians(ang)
            cx = (r_out + 0.85) * math.cos(rad)
            cy = (r_out + 0.85) * math.sin(rad)
            fc = flute_proto.copy()
            fc.translate(FreeCAD.Vector(cx, cy, 0.0))
            flutes.append(fc)
        cup = cup.cut(Part.makeCompound(flutes))

    return cup.removeSplitter()


def build_inner_thread_gauge(params):
    """Fast-print (~12 min) male plug gauge to verify inner stopper neck thread & O-ring land fit."""
    clr = _p(params, "ThreadRadialClearance")
    flank_deg = _p(params, "ThreadFlankAngle")
    r_th_maj = _p(params, "NeckInnerThreadMajorID") * 0.5 - clr
    r_th_min = _p(params, "NeckInnerThreadMinorID") * 0.5 - clr
    pitch = _p(params, "NeckInnerThreadPitch")
    starts = int(_p(params, "NeckInnerThreadStarts"))
    crest_w = _p(params, "StopperThreadCrestWidth")
    r_flange = _p(params, "StopperFlangeOD") * 0.5

    r_bore = r_th_min - 4.2  # 4.2 mm hollow sleeve wall
    pts = [
        FreeCAD.Vector(r_bore, 0, 0.0),
        FreeCAD.Vector(r_flange, 0, 0.0),
        FreeCAD.Vector(r_flange, 0, 4.0),
        FreeCAD.Vector(r_th_min, 0, 4.0),
        FreeCAD.Vector(r_th_min, 0, 19.0),
        FreeCAD.Vector(r_th_min - 1.5, 0, 21.0),
        FreeCAD.Vector(r_bore, 0, 21.0),
        FreeCAD.Vector(r_bore, 0, 0.0),
    ]
    ring = Part.Face(Part.makePolygon(pts)).revolve(
        FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 360
    )
    ring.rotate(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 37.0)

    # Crossbar for finger twisting
    bar = Part.makeBox(r_bore * 2.0 + 2.0, 5.0, 8.0, FreeCAD.Vector(-(r_bore + 1.0), -2.5, 0.0))
    ring = ring.fuse(bar)

    thread = make_thread_solid(
        r_th_min,
        r_th_maj,
        pitch,
        6.0,
        18.0,
        crest_w,
        flank_deg=flank_deg,
        overlap=0.35,
        starts=starts,
        is_female=False,
    )
    return ring.fuse(thread).removeSplitter()


def build_outer_thread_gauge(params):
    """Fast-print (~12 min) female collar gauge to verify outer cup shoulder thread fit."""
    clr = _p(params, "ThreadRadialClearance")
    flank_deg = _p(params, "ThreadFlankAngle")
    r_out = _p(params, "CupOuterOD") * 0.5
    r_th_maj = _p(params, "ShoulderOuterThreadMajorOD") * 0.5 + clr
    r_th_min = _p(params, "ShoulderOuterThreadMinorOD") * 0.5 + clr
    pitch = _p(params, "ShoulderOuterThreadPitch")
    starts = int(_p(params, "ShoulderOuterThreadStarts"))
    crest_w = _p(params, "CupThreadCrestWidth")

    h_g = 18.0
    pts = [
        FreeCAD.Vector(r_th_maj, 0, 1.0),
        FreeCAD.Vector(r_th_maj + 1.0, 0, 0.0),
        FreeCAD.Vector(r_out - 1.0, 0, 0.0),
        FreeCAD.Vector(r_out, 0, 1.0),
        FreeCAD.Vector(r_out, 0, h_g - 1.0),
        FreeCAD.Vector(r_out - 1.0, 0, h_g),
        FreeCAD.Vector(r_th_maj + 1.0, 0, h_g),
        FreeCAD.Vector(r_th_maj, 0, h_g - 1.0),
        FreeCAD.Vector(r_th_maj, 0, 1.0),
    ]
    ring = Part.Face(Part.makePolygon(pts)).revolve(
        FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 360
    )
    ring.rotate(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 37.0)

    thread = make_thread_solid(
        r_th_maj,
        r_th_min,
        pitch,
        2.0,
        h_g - 2.0,
        crest_w,
        flank_deg=flank_deg,
        overlap=0.35,
        starts=starts,
        is_female=True,
    )
    return ring.fuse(thread).removeSplitter()


def build_reference_neck_and_cutaway(params, stopper_shape, cup_shape):
    """Build 180-deg cutaway reference assembly to visually verify clearances, O-ring & threads."""
    r_in_maj = _p(params, "NeckInnerThreadMajorID") * 0.5
    r_in_min = _p(params, "NeckInnerThreadMinorID") * 0.5
    p_in = _p(params, "NeckInnerThreadPitch")
    s_in = int(_p(params, "NeckInnerThreadStarts"))

    r_out_maj = _p(params, "ShoulderOuterThreadMajorOD") * 0.5
    r_out_min = _p(params, "ShoulderOuterThreadMinorOD") * 0.5
    p_out = _p(params, "ShoulderOuterThreadPitch")
    s_out = int(_p(params, "ShoulderOuterThreadStarts"))

    # Schematic stainless neck collar (Z = 0 to 46.5 mm; stopper flange seats cleanly at Z = 46.5..48)
    pts = [
        FreeCAD.Vector(r_in_min, 0, 0.0),
        FreeCAD.Vector(r_out_min, 0, 0.0),
        FreeCAD.Vector(r_out_min, 0, 38.0),
        FreeCAD.Vector(r_in_maj + 1.5, 0, 44.0),
        FreeCAD.Vector(r_in_maj + 1.0, 0, 46.5),
        FreeCAD.Vector(r_in_maj, 0, 46.5),
        FreeCAD.Vector(r_in_maj, 0, 15.0),
        FreeCAD.Vector(r_in_min, 0, 12.0),
        FreeCAD.Vector(r_in_min, 0, 0.0),
    ]
    neck = Part.Face(Part.makePolygon(pts)).revolve(
        FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 360
    )
    neck.rotate(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 37.0)

    th_in = make_thread_solid(r_in_maj, r_in_min, p_in, 16.0, 41.0, 1.3, 45.0, 0.35, s_in, is_female=True)
    th_out = make_thread_solid(r_out_min, r_out_maj, p_out, 14.0, 32.0, 1.3, 45.0, 0.35, s_out, is_female=False)
    neck = neck.fuse(th_in).fuse(th_out)

    # Half-cut box (Y < 0 removed so open XZ cross-section faces Front/-Y camera)
    half_slice = Part.makeBox(200, 100, 200, FreeCAD.Vector(-100, -100, -50))

    neck_cut = neck.cut(half_slice)
    # Rotate cutaway stopper 90 deg so XZ cross-section displays the threaded flanks engaging neck threads
    stopper_rot = stopper_shape.copy()
    stopper_rot.rotate(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 90.0)
    stopper_cut = stopper_rot.cut(half_slice)

    # Cup inverted and screwed onto neck: cup rim (Z=80) sits at neck Z=12 -> Z_cup_inverted = 92 - Z
    cup_inv = cup_shape.copy()
    cup_inv.rotate(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(1, 0, 0), 180.0)
    cup_inv.translate(FreeCAD.Vector(0, 0, 92.0))
    cup_cut = cup_inv.cut(half_slice)

    # Silicone O-ring torus seated in stopper groove
    r_or_groove = _p(params, "ORingGrooveDia") * 0.5
    cs = _p(params, "ORingCrossSection")
    z_or = _p(params, "ORingGrooveBottomZ") + _p(params, "ORingGrooveSeatH") * 0.5 + 0.3
    oring = Part.makeTorus(r_or_groove + cs * 0.45, cs * 0.5, FreeCAD.Vector(0, 0, z_or))
    oring_cut = oring.cut(half_slice)

    return neck_cut, stopper_cut, cup_cut, oring_cut


def export_stl(shape, filepath, linear_deflection=0.05, angular_deflection=0.15):
    mesh = MeshPart.meshFromShape(
        Shape=shape, LinearDeflection=linear_deflection, AngularDeflection=angular_deflection, Relative=False
    )
    mesh.write(filepath)
    return mesh.CountFacets, mesh.isSolid()


def rebuild_all(doc=None, out_dir=None):
    if doc is None:
        doc = FreeCAD.ActiveDocument
    params = doc.getObject("Params")
    if out_dir is None:
        out_dir = os.path.dirname(doc.FileName) if doc.FileName else os.getcwd()
    os.makedirs(out_dir, exist_ok=True)
    stl_dir = os.path.join(out_dir, "stl_exports")
    step_dir = os.path.join(out_dir, "step_exports")
    os.makedirs(stl_dir, exist_ok=True)
    os.makedirs(step_dir, exist_ok=True)

    grp_print = doc.getObject("Print_Parts") or doc.addObject("App::DocumentObjectGroup", "Print_Parts")
    grp_assy = doc.getObject("Assembly_Verification") or doc.addObject("App::DocumentObjectGroup", "Assembly_Verification")

    def set_part(name, label, shape, group, pos, color):
        obj = doc.getObject(name)
        if obj is None:
            obj = doc.addObject("Part::Feature", name)
            group.addObject(obj)
        obj.Label = label
        obj.Shape = shape
        obj.Placement.Base = FreeCAD.Vector(*pos)
        if FreeCAD.GuiUp and hasattr(obj, "ViewObject") and obj.ViewObject:
            obj.ViewObject.ShapeColor = color
            obj.ViewObject.DisplayMode = "Shaded"
        return obj

    s_stopper = build_inner_stopper(params)
    s_cup = build_outer_cup(params)
    s_g_in = build_inner_thread_gauge(params)
    s_g_out = build_outer_thread_gauge(params)

    set_part("Inner_Stopper", "Inner_Stopper_10-08920", s_stopper, grp_print, (0, 0, 0), (0.16, 0.34, 0.22))
    set_part("Outer_Cup", "Outer_Cup_75x80mm", s_cup, grp_print, (88, 0, 0), (0.20, 0.38, 0.25))
    set_part("Gauge_Inner_Thread_Plug", "Gauge_Inner_Neck_Plug", s_g_in, grp_print, (-72, 0, 0), (0.86, 0.48, 0.14))
    set_part("Gauge_Outer_Thread_Collar", "Gauge_Outer_Shoulder_Collar", s_g_out, grp_print, (-72, 85, 0), (0.86, 0.48, 0.14))

    # Build cutaway assembly verification at X = 190, Y = 0
    neck_cut, stop_cut, cup_cut, oring_cut = build_reference_neck_and_cutaway(params, s_stopper, s_cup)
    set_part("Ref_Bottle_Neck_Cutaway", "Ref_Bottle_Neck_Cutaway", neck_cut, grp_assy, (190, 0, 0), (0.72, 0.74, 0.76))
    set_part("Assy_Stopper_Cutaway", "Assy_Stopper_Cutaway", stop_cut, grp_assy, (190, 0, 0), (0.16, 0.34, 0.22))
    set_part("Assy_Cup_Cutaway", "Assy_Cup_Cutaway", cup_cut, grp_assy, (190, 0, 0), (0.20, 0.38, 0.25))
    set_part("Assy_ORing_Cutaway", "Assy_ORing_42x3mm_Cutaway", oring_cut, grp_assy, (190, 0, 0), (0.85, 0.22, 0.18))

    doc.recompute()

    # Export STLs and STEPs
    exports = [
        ("Inner_Stopper", s_stopper),
        ("Outer_Cup", s_cup),
        ("Gauge_Inner_Thread_Plug", s_g_in),
        ("Gauge_Outer_Thread_Collar", s_g_out),
    ]
    report = []
    for name, shp in exports:
        stl_path = os.path.join(stl_dir, f"{name}.stl")
        step_path = os.path.join(step_dir, f"{name}.step")
        facets, is_solid = export_stl(shp, stl_path)
        shp.exportStep(step_path)
        bb = shp.BoundBox
        report.append(
            f"{name}: valid={shp.isValid()}, solids={len(shp.Solids)}, "
            f"bbox={bb.XLength:.2f}x{bb.YLength:.2f}x{bb.ZLength:.2f} mm, "
            f"vol={shp.Volume:.1f} mm3, stl_facets={facets}, mesh_solid={is_solid}"
        )

    # Calculate approximate cup fluid capacity up to 2 mm below rim (Z <= 78 mm)
    cup_water_plug = Part.makeCylinder(
        _p(params, "CupOuterOD") * 0.5 - 1.0,
        _p(params, "CupTotalHeight") - 2.0,
        FreeCAD.Vector(0, 0, 0),
    )
    # Subtract cup solid from bounding plug cylinder, keep interior solid
    hollow_diff = cup_water_plug.cut(s_cup)
    # Interior liquid volume is the solid containing (0, 0, t_base + 5)
    t_base = _p(params, "CupBaseThickness")
    inner_vol_ml = 0.0
    for sol in hollow_diff.Solids:
        if sol.isInside(FreeCAD.Vector(0, 0, t_base + 5.0), 0.1, True):
            inner_vol_ml = sol.Volume / 1000.0
            break

    if doc.FileName:
        doc.save()

    return report, inner_vol_ml


if __name__ == "__main__":
    rep, cap_ml = rebuild_all()
    for line in rep:
        print(line)
    print(f"Cup liquid capacity (filled to 2mm below rim): {cap_ml:.1f} mL ({cap_ml/29.5735:.2f} fl oz)")
