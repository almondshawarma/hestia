// Non-intrusive toggle-switch flipper (parametric)
// ---------------------------------------------------------------------------
// A bracket that mounts on existing faceplate screw holes (swap in longer
// M3.5 screws) and holds one servo per gang. The servo horn throws the toggle
// up/down. Fully reversible!
//
// GEOMETRY, in one breath: the toggle bat lives at each gang center and throws
// vertically (±Y). So the servo can't sit on top of it -- instead each servo is
// splayed sideways (±X) by SERVO_OFFSET, shaft pointing out of the wall, and a
// printed arm reaches back inboard to the bat. The arm's fork straddles the bat
// so the servo can push it UP and pull it DOWN. Sweeping the horn near the
// horizontal gives near-pure vertical motion at the bat -- that's why the servo
// goes to the side, not above.
//
// Measure the CAPITALISED params with calipers on YOUR plate, render, print,
// test, iterate. This is just a rough starting geometry.
//
// OpenSCAD because it's parametric + diffs in git, so one file can fit all.
// Publish this .scad as the source, plus exported .stl/.step (see cad/README.md).
// ---------------------------------------------------------------------------

/* [Measure these] */
PLATE_SCREW_SPACING = 83.3;  // mm, vertical distance between a toggle's two faceplate screws (standard strap = 3.28")
GANG_PITCH          = 46.0;  // mm, horizontal center-to-center between adjacent toggles (standard = 1.8125")
N_GANGS             = 2;     // fan + light
TOGGLE_LEN          = 12.0;  // mm, how far the bat sticks out past the plate (sets how deep the fork must reach)
BAT_W               = 7.0;   // mm, width of the toggle bat (sets the fork slot)
STANDOFF            = 16.0;  // mm, bracket stand-off from the wall (clears the toggle throw; see note below)

/* [Servo, SG90 defaults, use MG90S for stiff switches] */
SERVO_W          = 12.6;  // body width (the short axis; ends up vertical here)
SERVO_L          = 22.8;  // body length (the long axis; splayed horizontal, tucked to the side)
SERVO_TAB_SPAN   = 32.0;  // hole-to-hole across the mounting tabs (along the body length)
SERVO_TAB_HOLE   = 2.0;   // tab screw hole dia
SERVO_SHAFT_INSET = 5.5;  // output shaft's distance from the inboard end of the body -- MEASURE, SG90s vary
SERVO_DEPTH       = 22.5; // body depth, horn face to back -- MEASURE (sets how deep a "back" mount stands off)
SERVO_SHAFT_DIA   = 8.0;  // clearance hole for the horn/output boss to pass through the plate

/* [Layout] */
SERVO_OFFSET = 16.0;  // horizontal gap from toggle centerline to the servo shaft = the arm's reach.
                      // Must clear the switch frame: keep (SERVO_OFFSET - SERVO_SHAFT_INSET) > ~10.

// Which side of the plate the servo body sits on. The horn faces the plate either
// way, so the arm always sweeps just behind the plate at the bat -- this only
// changes where the bulk goes and how long the standoff/screws must be.
//   "front" = body faces the ROOM: short standoff (16 mm), servo visible, easiest fit.
//             Screw the servo tabs to the FRONT face.
//   "back"  = body hides in the GAP toward the wall: standoff auto-deepens to bury
//             the body (needs longer M3.5 screws) but looks tidier.
//             Screw the servo tabs to the BACK face.
SERVO_MOUNT = "front";

/* [Arm strength] */
ARM_TH    = 6.0;   // arm & fork thickness -- print the arm ON EDGE so layers don't peel under load
FORK_WALL = 3.0;   // each fork wall (2 mm snaps; 3 mm + the joining floor holds a stiff toggle)
FORK_H    = 7.0;   // how far the fork rises past the arm to stay hooked on the bat

/* [Build] */
WALL = 3.0;              // plate thickness
SCREW_HOLE = 3.8;        // clearance for M3.5 faceplate screws
$fn = 48;

// --- derived geometry --------------------------------------------------------
function gang_x(g)    = g * GANG_PITCH - (N_GANGS - 1) * GANG_PITCH / 2;
function gang_side(g) = gang_x(g) >= 0 ? 1 : -1;   // splay each servo OUTWARD, away from plate center

// outboard reach of a servo (shaft -> furthest tab), used to size the plate so bodies don't hang off
servo_out = SERVO_OFFSET + (SERVO_L / 2 - SERVO_SHAFT_INSET) + SERVO_TAB_SPAN / 2;

plate_w = (N_GANGS - 1) * GANG_PITCH + 2 * (servo_out + 8);   // margin each side
plate_h = PLATE_SCREW_SPACING + 30;

// Standoff actually used: never less than STANDOFF, and for a "back" mount deep
// enough to bury the servo body; for "front" just enough to clear the arm + bat.
standoff = max(STANDOFF,
               SERVO_MOUNT == "back" ? SERVO_DEPTH + 3 : max(TOGGLE_LEN, ARM_TH + FORK_H) + 3);

module screw_holes() {
    // drill the FULL height of the standoff boss, not just the plate --
    // otherwise the screw hits solid plastic and never reaches the wall.
    for (g = [0 : N_GANGS - 1])
        for (z = [-1, 1])
            translate([gang_x(g), z * PLATE_SCREW_SPACING / 2, -1])
                cylinder(d = SCREW_HOLE, h = standoff + 2);
}

// Servo surface-mount cutout: a clearance hole for the horn to reach through the
// plate, plus the two tab screw holes. The SHAFT (arm pivot) is at the local
// origin; the body sits on the front or back face (SERVO_MOUNT), not inside the
// plate. Placed & mirrored per gang in mount_plate().
module servo_mount() {
    // horn / output-boss clearance through the plate
    translate([0, 0, -1])
        cylinder(d = SERVO_SHAFT_DIA, h = WALL + 2);
    // tab screw holes, separated along the body length (X)
    body_cx = -SERVO_SHAFT_INSET + SERVO_L / 2;
    for (x = [-1, 1])
        translate([body_cx + x * SERVO_TAB_SPAN / 2, 0, -1])
            cylinder(d = SERVO_TAB_HOLE, h = WALL + 2);
}

module mount_plate() {
    difference() {
        // back plate, raised on standoffs so the servos clear the toggles
        union() {
            linear_extrude(WALL)
                offset(r = 4) offset(r = -4)   // rounded corners
                    square([plate_w, plate_h], center = true);
            // standoff bosses around each faceplate screw
            for (g = [0 : N_GANGS - 1])
                for (z = [-1, 1])
                    translate([gang_x(g), z * PLATE_SCREW_SPACING / 2, 0])
                        cylinder(d = 9, h = standoff);
        }
        screw_holes();
        // servo mounts: one per gang, splayed to the side of its toggle
        for (g = [0 : N_GANGS - 1])
            translate([gang_x(g) + gang_side(g) * SERVO_OFFSET, 0, 0])
                scale([gang_side(g), 1, 1])   // mirror for the left-hand gang
                    servo_mount();
    }
}

// Printed flipper arm: press-fits on the servo horn, reaches inboard to the bat,
// and forks around it so the servo can push UP and pull DOWN. One per gang
// (the fork is symmetric in Y, so the same part serves either side).
module push_arm(len = SERVO_OFFSET) {
    fork_gap   = BAT_W + 1.5;              // channel the bat rides in (a little slack)
    fork_outer = fork_gap + 2 * FORK_WALL; // outer size of the fork block
    difference() {
        union() {
            cylinder(d = 10, h = ARM_TH);          // hub over the horn
            // tapered arm -- hull blends hub into the tip so there's no sharp
            // stress riser at the root (the classic snap point)
            hull() {
                cylinder(d = 10, h = ARM_TH);
                translate([len, 0, ARM_TH / 2])
                    cube([0.1, fork_outer, ARM_TH], center = true);
            }
            // fork block at the tip
            translate([len - fork_outer / 2, -fork_outer / 2, 0])
                cube([fork_outer, fork_outer, ARM_TH + FORK_H]);
        }
        // slot for the bat -- cut from the top only, so a solid floor joins the two
        // walls and they can't splay/snap apart independently. Opening faces the switch.
        translate([len - fork_outer / 2 - 1, -fork_gap / 2, ARM_TH])
            cube([fork_outer + 2, fork_gap, FORK_H + 1]);
        cylinder(d = 2.5, h = ARM_TH + 1);   // horn screw
    }
}

mount_plate();
// print one flipper arm per gang, laid out beside the plate
for (g = [0 : N_GANGS - 1])
    translate([gang_x(g), -plate_h / 2 - 18, 0]) push_arm();

// ---------------------------------------------------------------------------
// STILL TO TUNE (the Z axis -- depth away from the wall):
//   * SERVO_MOUNT ("front"/"back") now sets the standoff depth automatically --
//     dry-fit against YOUR wall to pick which way the servo wants to sit, then
//     confirm the derived `standoff` gives real screws enough thread to bite.
//   * The horn/fork plane has to sit at the bat's height. TOGGLE_LEN tells you
//     how far the bat protrudes; set FORK_H and the servo's Z so the fork
//     actually engages the bat, not the air in front of it.
//
// PRINTING THE ARM (it's the weak link):
//   * Print it ON EDGE (arm standing up), not flat -- flat lays the layer lines
//     across the bending load and it'll delaminate at the root on a stiff switch.
//   * PETG over PLA, 4+ perimeters, >=40% infill. PLA creeps and is brittle here.
//   * An SG90 is only ~1.8 kg-cm; a tight toggle may need MG90S (metal gear) or
//     it'll strip its own plastic gears before the arm ever breaks.
// ---------------------------------------------------------------------------
