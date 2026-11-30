"""
annotateName.py
---------------
Draws student NAMES next to the head boxes of an annotated image.

 * Names come from the attendance CSVs (MyGroups + a dated attendance sheet).
 * Every name is attached to its box with an arrow.
 * Name labels never overlap each other, never leave the image, and are
   placed so their arrows avoid other labels (and, where possible, other faces).

Standalone use:
    python annotateName.py -f test_2C4
    python annotateName.py -f test_2C4 --group "Group 3" \
        --attendance "../Dataset/Attendance/AttendanceSystemCSE101 - 04_11_2026_D.csv"

From driver.py:
    import annotateName
    annotateName.run_name_annotation()
"""

import argparse
import csv
import math
import os
import sys

import cv2

import config
import visualizer
from cleanup import parse_raw_yolo_item

# ==========================================
# 🌐 CONFIGURATION (override any of these in config.py)
# ==========================================
GROUPS_CSV = config.ATTENDANCE_DIR + "MyGroups.csv"
ATTENDANCE_CSV = config.ATTENDANCE_DIR + "04_11_2026_D.csv"

PRESENT_VALUES = {"p", "present", "1", "yes", "y", "true", "✓", "✔"}

FONT = cv2.FONT_HERSHEY_SIMPLEX
BASE_FONT_SCALE = 0.6
MIN_FONT_SCALE = 0.3
FONT_THICKNESS = 1
LABEL_PAD = 4          # padding inside the label background
LABEL_GAP = 14         # min gap between a label and its own box (= min arrow length)
WRAP_AT = 12           # names longer than this are split over two lines
BANNER_RECT = (10, 10, 330, 55)  # summary banner: labels keep clear of it
LABEL_MARGIN = 2       # min gap between two labels
N_ANGLES = 24          # directions tried around each box
RADIAL_STEP = 10       # px step when moving a label outward

# BGR colours cycled per student so arrows are easy to follow
PALETTE = [
    (0, 0, 255), (255, 0, 0), (0, 160, 0), (0, 140, 255), (200, 0, 200),
    (200, 160, 0), (0, 200, 200), (120, 60, 255), (60, 120, 0), (255, 80, 160),
]


# ==========================================
# 📄 CSV LOADING
# ==========================================
def _read_csv(path):
    # utf-8-sig strips the BOM that Google Sheets / Excel exports add
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = [r for r in csv.reader(f)]
    rows = [[c.strip() for c in r] for r in rows if any(c.strip() for c in r)]
    return rows


def _find_col(header, keywords, exact=()):
    low = [h.lower() for h in header]
    for i, h in enumerate(low):
        if h in exact:
            return i
    for i, h in enumerate(low):
        if any(k in h for k in keywords):
            return i
    return None


ID_COLS = ("user id", "userid", "id", "roll no", "roll", "roll number", "email", "gmailid")


def _name_col(header):
    return _find_col(header, ["name"], exact=("name", "student name", "student"))


def load_groups(path):
    """Returns {group_name: [student names]}.

    Group column = 'Group'/'Team' (or 'Class' as in the MyGroups roster).
    If the sheet has a Name column but no group column, everyone goes into 'ALL'.
    If it has no Name column, it is read as one column per group.
    """
    rows = _read_csv(path)
    if not rows:
        return {}
    header, body = rows[0], rows[1:]
    name_i = _name_col(header)
    group_i = _find_col(header, ["group", "team"], exact=("class",))

    groups = {}
    if name_i is not None:
        for r in body:
            if len(r) > name_i and r[name_i]:
                g = r[group_i] if group_i is not None and len(r) > group_i and r[group_i] else "ALL"
                groups.setdefault(g, []).append(r[name_i])
    else:  # wide format
        for ci, g in enumerate(header):
            if g:
                groups[g] = [r[ci] for r in body if len(r) > ci and r[ci]]
    return groups


def load_roster_lookup(path):
    """Maps User Id / Roll No / Email (case-insensitive) -> student name."""
    rows = _read_csv(path)
    if not rows:
        return {}
    header, body = rows[0], rows[1:]
    name_i = _name_col(header)
    if name_i is None:
        return {}
    id_cols = [i for i, h in enumerate(header) if h.lower() in ID_COLS]
    lookup = {}
    for r in body:
        if len(r) <= name_i or not r[name_i]:
            continue
        for ci in id_cols:
            if len(r) > ci and r[ci]:
                lookup[r[ci].casefold()] = r[name_i]
    return lookup


def load_present_students(path, groups_csv=None):
    """Returns the ordered list of students marked present in the dated sheet.

    The sheet may identify students by Name, or by User Id / Roll No / Email
    (resolved through the MyGroups roster). With no status/present column,
    every listed student counts as present.
    """
    rows = _read_csv(path)
    if not rows:
        return []
    header, body = rows[0], rows[1:]
    name_i = _name_col(header)
    id_i = None
    lookup = {}
    if name_i is None:
        id_i = next((i for i, h in enumerate(header) if h.lower() in ID_COLS), None)
        if id_i is None:
            raise ValueError(f"No Name / User Id / Roll No column in '{path}'. Columns: {header}")
        lookup = load_roster_lookup(groups_csv or GROUPS_CSV)
    status_i = _find_col(header, ["status", "attend", "present"], exact=("p/a", "pa"))

    present = []
    for r in body:
        key_i = name_i if name_i is not None else id_i
        if len(r) <= key_i or not r[key_i]:
            continue
        if status_i is not None:
            val = r[status_i].strip().lower() if len(r) > status_i else ""
            if val not in PRESENT_VALUES:
                continue
        present.append(r[key_i] if name_i is not None else lookup.get(r[key_i].casefold(), r[key_i]))
    return present


def resolve_names(attendance_csv=None, groups_csv=None, group=None):
    """Present students from the dated sheet, optionally limited to one group."""
    present = load_present_students(attendance_csv or ATTENDANCE_CSV, groups_csv)
    if group:
        groups = load_groups(groups_csv or GROUPS_CSV)
        match = next((g for g in groups if g.lower() == group.lower()), None)
        if match is None:
            raise ValueError(f"Group '{group}' not found. Available: {list(groups)}")
        members = {n.casefold() for n in groups[match]}
        present = [n for n in present if n.casefold() in members]
    return present


# ==========================================
# 📐 GEOMETRY HELPERS  (rects are (x1, y1, x2, y2))
# ==========================================
def _rect_overlap_area(a, b, pad=0):
    w = min(a[2], b[2] + pad) - max(a[0], b[0] - pad)
    h = min(a[3], b[3] + pad) - max(a[1], b[1] - pad)
    return w * h if w > 0 and h > 0 else 0.0


def _segment_hits_rect(p, q, r):
    """Liang-Barsky segment vs rectangle test."""
    x0, y0 = p
    dx, dy = q[0] - x0, q[1] - y0
    t0, t1 = 0.0, 1.0
    for pp, qq in ((-dx, x0 - r[0]), (dx, r[2] - x0), (-dy, y0 - r[1]), (dy, r[3] - y0)):
        if pp == 0:
            if qq < 0:
                return False
        else:
            t = qq / pp
            if pp < 0:
                t0 = max(t0, t)
            else:
                t1 = min(t1, t)
            if t0 > t1:
                return False
    return True


def _clamp_point(pt, r):
    return (min(max(pt[0], r[0]), r[2]), min(max(pt[1], r[1]), r[3]))


def _arrow_endpoints(label_rect, box_rect):
    """Arrow runs from the label edge nearest the box to the box edge nearest the label."""
    cx, cy = (box_rect[0] + box_rect[2]) / 2, (box_rect[1] + box_rect[3]) / 2
    start = _clamp_point((cx, cy), label_rect)
    end = _clamp_point(start, box_rect)
    return start, end


# ==========================================
# 🧩 LABEL PLACEMENT
# ==========================================
def _wrap(text):
    """Split long names over two lines at the space nearest the middle."""
    if len(text) <= WRAP_AT or " " not in text:
        return [text]
    mid = len(text) / 2
    cut = min((i for i, c in enumerate(text) if c == " "), key=lambda i: abs(i - mid))
    return [text[:cut], text[cut + 1:]]


def _try_place(boxes, texts, scale, img_w, img_h, strict_arrows=True, avoid_faces=True, k=1.0):
    """Greedy placement. Returns list of dicts or None if any label can't be placed."""
    pad, gap, margin, step = LABEL_PAD * k, LABEL_GAP * k, LABEL_MARGIN * k, RADIAL_STEP * k
    thick = max(1, int(round(FONT_THICKNESS * k)))
    sizes = []
    for t in texts:
        lines = _wrap(t)
        dims = [cv2.getTextSize(l, FONT, scale, thick) for l in lines]
        tw = max(d[0][0] for d in dims)
        th = max(d[0][1] for d in dims)
        line_h = th + max(d[1] for d in dims) + 2
        sizes.append((tw + 2 * pad, len(lines) * line_h + 2 * pad, th, line_h, lines))

    # Place crowded boxes first: they have the fewest free options.
    centers = [((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for b in boxes]
    def crowd(i):
        return -sum(
            1 for j in range(len(boxes))
            if j != i and math.dist(centers[i], centers[j]) < 150
        )
    order = sorted(range(len(boxes)), key=crowd)

    placed = {}        # idx -> dict(rect, start, end)
    max_t = int(math.hypot(img_w, img_h))
    angles = [2 * math.pi * k / N_ANGLES for k in range(N_ANGLES)]

    for i in order:
        bx = boxes[i]
        lw, lh = sizes[i][0], sizes[i][1]
        best, best_cost = None, float("inf")
        t = 4 * k

        while t <= max_t and t < best_cost:
            for a in angles:
                # label centre at distance t from box centre, then require clearance
                lcx = centers[i][0] + math.cos(a) * (t + (bx[2] - bx[0]) / 2 * abs(math.cos(a)))
                lcy = centers[i][1] + math.sin(a) * (t + (bx[3] - bx[1]) / 2 * abs(math.sin(a)))
                rect = (lcx - lw / 2, lcy - lh / 2, lcx + lw / 2, lcy + lh / 2)

                # hard: stay inside image
                if rect[0] < 0 or rect[1] < 0 or rect[2] > img_w or rect[3] > img_h:
                    continue
                # hard: keep clear of own box
                if _rect_overlap_area(rect, bx, pad=gap) > 0:
                    continue
                # hard: keep clear of the summary banner
                if _rect_overlap_area(rect, tuple(v * k for v in BANNER_RECT)) > 0:
                    continue
                # hard (first passes): never sit on top of another face
                if avoid_faces and any(
                        _rect_overlap_area(rect, bj, pad=2) > 0
                        for j, bj in enumerate(boxes) if j != i):
                    continue
                # hard: never overlap another label
                if any(_rect_overlap_area(rect, p["rect"], pad=margin) > 0
                       for p in placed.values()):
                    continue

                start, end = _arrow_endpoints(rect, bx)

                if strict_arrows:
                    # hard: arrow must not run through another label
                    if any(_segment_hits_rect(start, end, p["rect"]) for p in placed.values()):
                        continue
                    # hard: previously drawn arrows must not run through this label
                    if any(_segment_hits_rect(p["start"], p["end"], rect) for p in placed.values()):
                        continue

                # soft: avoid covering other faces / arrows crossing other faces
                cost = math.dist(start, end)
                for j, bj in enumerate(boxes):
                    if j == i:
                        continue
                    ov = _rect_overlap_area(rect, bj)
                    if ov > 0:
                        cost += 400 + ov * 0.05
                    if _segment_hits_rect(start, end, bj):
                        cost += 150
                if cost < best_cost:
                    best_cost = cost
                    best = {"rect": rect, "start": start, "end": end}
            t += step

        if best is None:
            return None
        placed[i] = best

    result = []
    for i in range(len(boxes)):
        p = placed[i]
        p.update(text=texts[i], size=sizes[i], scale=scale)
        result.append(p)
    return result


def place_labels(boxes, texts, img_w, img_h, k=1.0):
    """Try progressively relaxed rules, shrinking the font at each level.

    Level 1: no label on a face, no arrow through a label  (ideal)
    Level 2: faces may be covered, arrows still avoid labels
    Level 3: arrows may cross labels
    Labels NEVER overlap each other at any level.
    """
    levels = [(True, True), (True, False), (False, False)]
    for strict_arrows, avoid_faces in levels:
        scale = BASE_FONT_SCALE * k
        while scale >= MIN_FONT_SCALE * k:
            res = _try_place(boxes, texts, scale, img_w, img_h, strict_arrows, avoid_faces, k)
            if res:
                if not avoid_faces:
                    print("   ⚠️ Crowded image: some labels may cover other faces.")
                if not strict_arrows:
                    print("   ⚠️ Crowded image: some arrows may cross other labels.")
                return res, scale
            scale *= 0.9
    return None, MIN_FONT_SCALE * k


# ==========================================
# 🖼️ MAIN ANNOTATION FUNCTION
# ==========================================
def _load_pixel_boxes(json_path, img_w, img_h):
    boxes = []
    for item in visualizer.load_annotations(json_path):
        p = parse_raw_yolo_item(item)
        if not p:
            continue
        x1, y1, x2, y2 = p["corner"]
        boxes.append((
            max(0, x1 * img_w), max(0, y1 * img_h),
            min(img_w, x2 * img_w), min(img_h, y2 * img_h),
        ))
    return boxes


def annotate_names(img_path, json_path, output_path, names):
    """Draws boxes + non-overlapping name labels with arrows.

    `names` are assigned to boxes in annotation order (the order produced by
    the row-by-row sort in cleanup.py).
    """
    image = cv2.imread(img_path)
    if image is None:
        print(f"❌ Error: Could not load image at '{img_path}'.")
        return None
    img_h, img_w = image.shape[:2]

    boxes = _load_pixel_boxes(json_path, img_w, img_h)
    if not boxes:
        print("⚠️ No boxes found in annotation file; nothing to label.")
        return None

    texts = [names[i] if i < len(names) else f"Unknown #{i + 1}" for i in range(len(boxes))]

    k = max(1.0, img_w / 1400.0)   # scale all drawing with photo resolution
    placements, scale = place_labels(boxes, texts, img_w, img_h, k)
    if placements is None:
        print("❌ Could not place all labels without overlap (too many boxes?).")
        return None

    t1, t2 = max(1, int(round(k))), max(2, int(round(2 * k)))
    pad = LABEL_PAD * k
    for i, (bx, pl) in enumerate(zip(boxes, placements)):
        color = PALETTE[i % len(PALETTE)]
        x1, y1, x2, y2 = (int(v) for v in bx)
        cv2.rectangle(image, (x1, y1), (x2, y2), color, t2)

        lx1, ly1, lx2, ly2 = (int(v) for v in pl["rect"])
        _, _, th, line_h, lines = pl["size"]

        # arrow first so the label sits on top of its tail
        sx, sy = pl["start"]
        ex, ey = pl["end"]
        length = math.dist((sx, sy), (ex, ey))
        if length >= 3:
            tip = min(0.35, 10.0 * k / length)
            cv2.arrowedLine(image, (int(sx), int(sy)), (int(ex), int(ey)),
                            color, t2, cv2.LINE_AA, tipLength=tip)

        cv2.rectangle(image, (lx1, ly1), (lx2, ly2), (255, 255, 255), -1)
        cv2.rectangle(image, (lx1, ly1), (lx2, ly2), color, t1)
        for n, line in enumerate(lines):
            cv2.putText(image, line, (int(lx1 + pad), int(ly1 + pad + th + n * line_h)),
                        FONT, scale, (0, 0, 0), t1, cv2.LINE_AA)

    # Summary banner
    banner = f"Named: {min(len(names), len(boxes))}/{len(boxes)} heads"
    bx1, by1, bx2, by2 = (int(v * k) for v in BANNER_RECT)
    cv2.rectangle(image, (bx1, by1), (bx2, by2), (0, 0, 0), -1)
    cv2.putText(image, banner, (int(20 * k), int(42 * k)), FONT, 0.8 * k, (0, 255, 0), t2, cv2.LINE_AA)

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    cv2.imwrite(output_path, image)

    print(f"✅ Name annotation complete for '{os.path.basename(img_path)}'")
    print(f"   ├─ Boxes            : {len(boxes)}")
    print(f"   ├─ Names available  : {len(names)}")
    if len(names) < len(boxes):
        print(f"   ├─ ⚠️ {len(boxes) - len(names)} box(es) have no name (labelled 'Unknown')")
    elif len(names) > len(boxes):
        print(f"   ├─ ⚠️ {len(names) - len(boxes)} present student(s) have no box: "
              f"{names[len(boxes):]}")
    print(f"   ├─ Font scale used  : {scale:.2f}")
    print(f"   └─ Saved            : '{output_path}'")
    return output_path


# ==========================================
# 🔎 INPUT DISCOVERY (image name -> CSV files)
# ==========================================
def _cli_image_arg():
    """Raw value of -f/--file (may be a bare name or a path like ../x/04_11_2026_D.jpg)."""
    args = sys.argv[1:]
    for i, a in enumerate(args):
        if a in ("-f", "--file") and i + 1 < len(args):
            return args[i + 1]
    return None


def resolve_image(image_arg=None):
    """Returns (image_name, image_path). Accepts a bare name, a file name or a full path."""
    image_arg = image_arg or _cli_image_arg()
    if not image_arg:
        return config.IMAGE_NAME, config.get_image_path(config.IMAGE_NAME)
    name = os.path.splitext(os.path.basename(image_arg))[0]
    if os.path.isfile(image_arg):
        return name, image_arg
    return name, config.get_image_path(name)


def _search_dirs(image_path):
    img_dir = os.path.dirname(os.path.abspath(image_path))
    dirs = [ATTENDANCE_DIR, img_dir, os.path.dirname(img_dir), os.getcwd()]
    seen, out = set(), []
    for d in dirs:
        d = os.path.abspath(d)
        if d not in seen and os.path.isdir(d):
            seen.add(d)
            out.append(d)
    return out


def find_csv(suffix, image_path):
    """Finds '<anything>suffix.csv' (e.g. 'AttendanceSystemCSE101 - 04_11_2026_D.csv').

    Looks in the attendance folder, the image's folder, the Dataset folder and the
    working directory, then searches the Dataset folder recursively.
    """
    target = f"{suffix}.csv".casefold()

    def matches(fn):
        low = fn.casefold()
        return low == target or low.endswith(" - " + target) or low.endswith("_" + target)

    dirs = _search_dirs(image_path)
    for d in dirs:
        for fn in sorted(os.listdir(d)):
            if matches(fn):
                return os.path.join(d, fn)
    if len(dirs) > 1:
        for root, _, files in os.walk(dirs[2] if len(dirs) > 2 else dirs[-1]):
            for fn in sorted(files):
                if matches(fn):
                    return os.path.join(root, fn)

    available = sorted({fn for d in dirs for fn in os.listdir(d) if fn.lower().endswith(".csv")})
    raise FileNotFoundError(
        f"No CSV matching '*{suffix}.csv' found in {dirs}. CSVs seen: {available or 'none'}"
    )


# ==========================================
# 🚀 DRIVER ENTRY POINT
# ==========================================
def run_name_annotation(image_arg=None, attendance_csv=None, groups_csv=None, group=None):
    """CSV files are auto-detected from the image name unless given explicitly.

    04_11_2026_D.jpg  ->  '... - 04_11_2026_D.csv'  (attendance)
                          '... - MyGroups.csv'      (roster)
    """
    image_name, image_path = resolve_image(image_arg)
    if not os.path.isfile(image_path):
        raise FileNotFoundError(f"Image not found: '{image_path}'")
    annotation_path = config.get_annotation_path(image_name)
    ext = os.path.splitext(image_path)[1] or IMAGE_EXTN
    output_path = os.path.join(NAMED_PATH, f"{image_name}{ext}")

    attendance_csv = attendance_csv or find_csv(image_name, image_path)
    groups_csv = groups_csv or find_csv("MyGroups", image_path)
    print(f"📄 Attendance CSV : {attendance_csv}")
    print(f"📄 Roster CSV     : {groups_csv}")

    names = resolve_names(attendance_csv, groups_csv, group)
    return annotate_names(image_path, annotation_path, output_path, names)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-f", "--file", default=None, help="Image name or path (e.g. ../Dataset/RawPicture/04_11_2026_D.jpg)")
    ap.add_argument("--attendance", default=None, help="Override: dated attendance CSV")
    ap.add_argument("--groups", default=None, help="Override: MyGroups CSV")
    ap.add_argument("--group", default=None, help="Restrict names to this group/class")
    args, _ = ap.parse_known_args()
    try:
        run_name_annotation(args.file, args.attendance, args.groups, args.group)
    except (FileNotFoundError, ValueError) as e:
        print(f"❌ {e}")
        sys.exit(1)
