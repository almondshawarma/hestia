// Coaxial toggle-switch flipper (parametric) -- AXIS-ALIGNED VARIANT
// ---------------------------------------------------------------------------
// Sibling to toggle_flipper.scad. Same job (a reversible bracket on the
// faceplate screws, one servo per gang), different mechanism.
//
// THE IDEA: a toggle switch is itself a little rocker -- the bat pivots about a
// horizontal (left-right) axis buried just behind the plate and swings in an
// arc. The lever version fights an ARC MISMATCH: the servo's arc and the bat's
// arc have different centers, so a sweeping finger binds/slips and the end
// angles are fussy. Here we instead lay the servo ON ITS SIDE so its shaft
// axis is horizontal (±X) and roughly COAXIAL with the toggle's own pivot line.
// Now the horn and the bat rotate about the same center -- pure arc-to-arc, no
// binding, and calibration is trivial.
//
// CONTROL (prior art, and it matters for the geometry): don't position, just
// snap past the bat's over-center detent, then RETURN TO CENTER and detach the
// servo so the switch still works by hand. See the ESPHome sketch at the bottom.
// Because of that, the finger's slot is LOOSE -- the bat floats in it at center.
//
// CONVENTION: Z = 0 at the wall surface, +Z out into the room. The plate floats
// at Z = standoff. The toggle pivot sits at ~(gang_x, PIVOT_Y, PIVOT_Z), a few
// mm proud of the wall. The bat swings in the X = gang_x plane. MEASURE/eyeball
// PIVOT_* on your switch and refine -- that alignment is the whole point.
// ---------------------------------------------------------------------------

/* [Measure these] */
PLATE_SCREW_SPACING = 83.3;  // mm, a toggle's two faceplate screws (standard strap = 3.28")
GANG_PITCH          = 46.0;  // mm, center-to-center between adjacent toggles (standard = 1.8125")
N_GANGS             = 2;
BAT_W               = 7.0;   // mm, toggle bat width (sets the finger slot)

/* [Toggle pivot -- eyeball, then refine by dry-fit] */
PIVOT_Y      = 0.0;   // vertical offset of the pivot from the gang center (usually ~0)
PIVOT_FROM_WALL = 4.0; // mm the pivot line sits OUT from the wall (switch mech is slightly proud)
BAT_R        = 12.0;  // mm from pivot to where the finger grips the bat (~ how far the bat sticks out)

/* [Servo, SG90 -- laid on its side, shaft horizontal] */
SERVO_TAB_SPAN = 32.0;  // hole-to-hole across the mounting tabs (here: separated vertically, Y)
SERVO_TAB_HOLE = 2.0;
SERVO_SHAFT_DIA = 8.0;  // horn/output-boss clearance through the bracket wall
SERVO_OFFSET   = 15.0;  // mm from toggle centerline (X) out to the bracket wall / shaft entry

/* [Finger strength -- print ON EDGE, PETG] */
ARM_TH    = 6.0;
FORK_WALL = 3.0;
FORK_H    = 8.0;
SLOT_SLACK = 3.0;   // EXTRA slot width beyond the bat -- keep loose so the bat floats free for manual use

/* [Build] */
WALL = 3.0;
SCREW_HOLE = 3.8;
BRK = 3.0;          // servo bracket wall thickness
$fn = 48;

// --- derived geometry --------------------------------------------------------
function gang_x(g)    = g * GANG_PITCH - (N_GANGS - 1) * GANG_PITCH / 2;
function gang_side(g) = gang_x(g) >= 0 ? 1 : -1;   // servo splays outward

// standoff must lift the plate off the wall far enough that the pivot (and the
// servo shaft aimed at it) clears, plus a little room for the finger to swing.
standoff = PIVOT_FROM_WALL + BAT_R + 8;
z_shaft  = PIVOT_FROM_WALL;                 // servo shaft height above the wall = pivot depth
z_plate  = standoff;                        // plate back face sits here

plate_w = (N_GANGS - 1) * GANG_PITCH + 2 * (SERVO_OFFSET + BRK + 10);
plate_h = PLATE_SCREW_SPACING + 30;

module screw_holes() {
    for (g = [0 : N_GANGS - 1])
        for (z = [-1, 1])
            translate([gang_x(g), z * PLATE_SCREW_SPACING / 2, z_plate - 1])
                cylinder(d = SCREW_HOLE, h = standoff + 2);   // through plate + full standoff
}

module plate_base() {
    difference() {
        union() {
            // floating faceplate, rounded corners
            translate([0, 0, z_plate])
                linear_extrude(WALL)
                    offset(r = 4) offset(r = -4)
                        square([plate_w, plate_h], center = true);
            // standoff bosses from the wall up to the plate
            for (g = [0 : N_GANGS - 1])
                for (z = [-1, 1])
                    translate([gang_x(g), z * PLATE_SCREW_SPACING / 2, 0])
                        cylinder(d = 9, h = z_plate);
        }
        screw_holes();
    }
}

// Servo held on its side: shaft axis horizontal (X), aimed inboard at the toggle
// pivot line. Body sits outboard; tabs bolt to a wall in the Y-Z plane. Built for
// the RIGHT-hand gang (shaft points -X toward the toggle); mirrored for the left.
module servo_side_bracket() {
    wall_y = SERVO_TAB_SPAN / 2 + 6;   // half-height of the bracket wall
    difference() {
        union() {
            // the wall the servo bolts to (in Y-Z), just outboard of the shaft
            translate([SERVO_OFFSET, -wall_y, 0])
                cube([BRK, 2 * wall_y, z_shaft + wall_y]);
            // gusset tying the wall back to the plate so it can't fold over
            translate([SERVO_OFFSET, -BRK / 2, 0])
                rotate([0, -45, 0])
                    cube([1.5 * z_plate, BRK, BRK]);
        }
        // shaft/horn clearance, on the pivot line
        translate([SERVO_OFFSET - 1, PIVOT_Y, z_shaft])
            rotate([0, 90, 0]) cylinder(d = SERVO_SHAFT_DIA, h = BRK + 2);
        // tab screw holes, separated vertically
        for (y = [-1, 1])
            translate([SERVO_OFFSET - 1, PIVOT_Y + y * SERVO_TAB_SPAN / 2, z_shaft])
                rotate([0, 90, 0]) cylinder(d = SERVO_TAB_HOLE, h = BRK + 2);
    }
}

module bracket() {
    plate_base();
    for (g = [0 : N_GANGS - 1])
        translate([gang_x(g), 0, 0])
            scale([gang_side(g), 1, 1])
                servo_side_bracket();
}

// Printed finger: presses on the horn, reaches radius BAT_R to the bat, and
// slots LOOSELY around it. Because the shaft is coaxial with the pivot, this
// slot tracks the bat through the whole throw without binding. Modelled flat for
// printing (hub axis = local Z); on assembly the hub goes on the sideways horn.
module flipper_finger(len = BAT_R) {
    slot_gap  = BAT_W + SLOT_SLACK;
    fork_outer = slot_gap + 2 * FORK_WALL;
    difference() {
        union() {
            cylinder(d = 10, h = ARM_TH);              // hub over the horn
            hull() {                                    // tapered arm, no sharp root
                cylinder(d = 10, h = ARM_TH);
                translate([len, 0, ARM_TH / 2])
                    cube([0.1, fork_outer, ARM_TH], center = true);
            }
            translate([len - fork_outer / 2, -fork_outer / 2, 0])
                cube([fork_outer, fork_outer, ARM_TH + FORK_H]);
        }
        // loose slot -- floor joins the walls; bat floats free here at center
        translate([len - fork_outer / 2 - 1, -slot_gap / 2, ARM_TH])
            cube([fork_outer + 2, slot_gap, FORK_H + 1]);
        cylinder(d = 2.5, h = ARM_TH + 1);   // horn screw
    }
}

bracket();
// one finger per gang, laid out beside the plate to print
for (g = [0 : N_GANGS - 1])
    translate([gang_x(g), -plate_h / 2 - 18, 0]) flipper_finger();

// ---------------------------------------------------------------------------
// STILL TO TUNE:
//   * PIVOT_FROM_WALL / BAT_R / SERVO_OFFSET set where the shaft aims. Dry-fit,
//     eyeball the bat's real pivot, and nudge until the horn axis lines up with
//     it -- the closer the alignment, the less the slot has to slop.
//   * Keep SLOT_SLACK generous: the bat must slide freely in the slot at center
//     so the switch is still hand-operable (see control sketch below).
//   * SG90 ~1.8 kg-cm; stiff toggle -> MG90S. Print the finger ON EDGE, PETG.
//
// ESPHome (snap past center, recenter, detach -- so it stays manual):
//   substitutions: { up_position: 40%, down_position: -40%, center_position: 0% }
//   on:  servo.write up   -> delay 1s -> servo.write center -> delay 2s -> servo.detach
//   off: servo.write down -> delay 1s -> servo.write center -> delay 2s -> servo.detach
//   Tune up/down until it flips reliably without stalling at end-of-travel.
// ---------------------------------------------------------------------------
