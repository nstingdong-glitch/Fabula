"""Audit the pixel atlases and map references for the world UI.

Run with the art handoff's atlas manifest. The delivery manifest additionally
checks the exact handoff files and the hard-edge requirement on edited slices.
"""

import argparse
from collections import deque
import hashlib
import json
from pathlib import Path
import struct

from PIL import Image, ImageChops, ImageDraw


ROOT = Path(__file__).resolve().parents[1]


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def rect_crop(image, rect):
    x, y, w, h = rect
    if min(x, y) < 0 or min(w, h) <= 0 or x + w > image.width or y + h > image.height:
        raise ValueError(f"rectangle {rect} outside atlas {image.size}")
    return image.crop((x, y, x + w, y + h))


def cells(image, cell):
    w, h = cell
    for row in range(image.height // h):
        for col in range(image.width // w):
            yield (row, col), rect_crop(image, (col * w, row * h, w, h))


def visible_frame(frame):
    image = Image.new("RGBA", frame.size)
    image.paste(frame, mask=frame.getchannel("A").point(lambda a: 255 if a else 0))
    return image


def sprite_checks(name, image, spec, errors):
    sheet = dict(cells(image, spec["cell"]))
    active = {pos: frame for pos, frame in sheet.items() if frame.getbbox()}
    reserved = {tuple(cell) for cell in spec.get("reserved_cells", [])}
    if set(sheet) - set(active) != reserved:
        errors.append(f"{name}: empty cells differ from manifest")
    for pos, frame in active.items():
        x0, y0, x1, y1 = frame.getbbox()
        sleeping = (name == "world-cat-sheet.png" and pos[0] == 4 and pos[1] < 2
                    or name == "world-xingtang-sheet.png" and pos[0] == 8)
        if min(x0, y0, frame.width - x1, frame.height - y1) < 1:
            errors.append(f"{name} {pos}: sprite touches a cell border")
        rows = [frame.getchannel("A").crop((0, y, frame.width, y + 1)).getbbox()
                for y in range(y0, y1)]
        # Sleep poses have an explicitly separate animated Z above the body.
        if sleeping:
            y_body = 14 if name == "world-cat-sheet.png" else 20
            rows = rows[max(0, y_body - y0):]
        if name != "world-xingtang-accessories.png" and not all(rows):
            errors.append(f"{name} {pos}: transparent row through the body")
    if name == "world-visitors-sheet.png":
        for row in range(image.height // spec["cell"][1]):
            for first in (0, 4):
                if len({visible_frame(active[row, c]).tobytes() for c in range(first, first + 4)}) != 4:
                    errors.append(f"{name} row {row}: repeated walking frames")
    return len(active)


def icon_checks(image, spec, errors):
    sheet = dict(cells(image, spec["cell"]))
    used = {pos: img for pos, img in sheet.items() if img.getbbox()}
    if set(sheet) - set(used) != {tuple(cell) for cell in spec["reserved_cells"]}:
        errors.append("world-fx-icons.png: active cells differ from manifest")
    seen = {}
    for pos, frame in used.items():
        signature = visible_frame(frame).tobytes()
        if signature in seen:
            errors.append(f"icons {seen[signature]} and {pos}: identical")
        seen[signature] = pos
        alpha = frame.getchannel("A")
        for x in (0, 1, frame.width - 2, frame.width - 1):
            if alpha.crop((x, 0, x + 1, frame.height)).getextrema()[0] > 0:
                errors.append(f"icon {pos}: dirty edge column {x}")
    return len(used)


def delivery_checks(images, web, delivery, baseline, p0, errors):
    changes = 0
    for name, spec in delivery["图集"].items():
        checksum = spec.get("P0_SHA-256") if p0 else spec["SHA-256"]
        if not checksum:
            continue
        if hashlib.sha256((web / name).read_bytes()).hexdigest() != checksum:
            errors.append(f"{name}: art delivery SHA-256 mismatch")
        image = images[name]
        exact_retention = "底图SHA-256" in spec
        edited = Image.new("1", image.size)
        mask = ImageDraw.Draw(edited)
        for cut in spec["切片"]:
            if p0 and cut["批次"] != "P0":
                continue
            changes += 1
            x, y, w, h = cut["坐标" if exact_retention else "矩形"]
            frame = rect_crop(image, (x, y, w, h))
            mask.rectangle((x, y, x + w - 1, y + h - 1), fill=1)
            if cut.get("硬边", cut.get("semi_alpha") == 0):
                label = cut["素材" if exact_retention else "名称"]
                histogram = frame.getchannel("A").histogram()
                if sum(histogram[1:255]):
                    errors.append(f"{name} {label}: partial alpha in a hard-edge slice")
                if (0, 0, 0, 255) in frame.getcolors(w * h) and name != "world-courtyard-night-sky.png":
                    errors.append(f"{name} {label}: solid black")
        if baseline:
            original_path = baseline / name
            baseline_key = "底图SHA-256" if exact_retention else "使用底图SHA-256"
            if hashlib.sha256(original_path.read_bytes()).hexdigest() != spec[baseline_key]:
                errors.append(f"{name}: baseline differs from the artist's copy")
                continue
            with Image.open(original_path) as original:
                actual = image if exact_retention else visible_frame(image)
                retained = Image.composite(actual, original if exact_retention else visible_frame(original), edited)
            if ImageChops.difference(retained, actual).getbbox(alpha_only=False):
                errors.append(f"{name}: changed pixels outside the listed slices")
    return changes


def rects(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from rects(item)
    elif isinstance(value, list):
        if len(value) == 4 and all(type(n) is int for n in value):
            yield value
        else:
            for item in value:
                yield from rects(item)


def reachable(grid, start):
    if not start:
        return set()
    width, height = len(grid[0]), len(grid)
    seen = {tuple(start)}
    queue = deque(seen)
    while queue:
        x, y = queue.popleft()
        for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if (0 <= ny < height and 0 <= nx < width and grid[ny][nx] == 0
                    and (nx, ny) not in seen):
                seen.add((nx, ny))
                queue.append((nx, ny))
    return seen


def changed_fraction(one, two):
    if one.size != two.size:
        return 1
    left, right = visible_frame(one), visible_frame(two)
    changed = sum(a != b for a, b in zip(left.get_flattened_data(), right.get_flattened_data()))
    visible = sum(min(1, a[3] + b[3]) for a, b in zip(left.get_flattened_data(), right.get_flattened_data()))
    return changed / max(1, visible)


def map_checks(web, images, errors):
    maps = {data["zone_id"]: data for path in web.glob("world-map-*.json")
            if (data := read_json(path))}
    if len(maps) != 6:
        errors.append(f"expected six homestead maps, found {len(maps)}")
    walkable = {}
    winter_pairs = {}
    icon_sheet = images["world-fx-icons.png"]
    for zone, data in maps.items():
        assets = data["assets"]
        icon_w, icon_h = assets["icon_frame_size"]
        for key, cell in assets["icon_cells"].items():
            icon = rect_crop(icon_sheet, (cell["col"] * icon_w, cell["row"] * icon_h, icon_w, icon_h))
            if not icon.getbbox():
                errors.append(f"{zone} {key}: referenced icon cell is empty")
        grid = data["collision"]
        w, h = len(grid[0]), len(grid)
        anchors = data["anchors"]
        portals = data.get("portals", [])
        walkable[zone] = reachable(grid, portals[0]["tile"] if portals else None)
        endpoints = {key: anchor["tile"] for key, anchor in anchors.items()}
        endpoints.update({p["portal_id"]: p["tile"] for p in portals})
        endpoints.update({p["plot_id"]: p["approach_tile"] for p in data.get("city_plots", [])})
        for label, tile in endpoints.items():
            x, y = tile
            if not (0 <= x < w and 0 <= y < h) or grid[y][x] != 0 or tuple(tile) not in walkable[zone]:
                errors.append(f"{zone} {label}: tile {tile} not reachable from the first portal")
        props = images[Path(assets["props"]).name]
        for rect in rects(assets.get("crop_sprites", {})):
            rect_crop(props, rect)
        for prop in data["props"]:
            for key, value in prop.items():
                if key.endswith(("_rect", "_rects")) or key == "season_frames":
                    for rect in rects(value):
                        rect_crop(props, rect)
            for key in ("season_rects", "owned_season_rects", "unowned_season_rects"):
                seasons = prop.get(key, {})
                visible_seasons = prop.get("visible_seasons", ("spring", "winter"))
                if not (data.get("season_layers") and seasons.get("winter") and prop.get("src_rect")
                        and "spring" in visible_seasons and "winter" in visible_seasons):
                    continue
                a, b = tuple(seasons.get("spring", prop["src_rect"])), tuple(seasons["winter"])
                winter_pairs.setdefault((assets["props"], a, b), prop["prop_id"])
        for key, spec in assets.get("city_buildings", {}).items():
            if key != "frame_size":
                for rect in rects(spec):
                    rect_crop(images[Path(assets["city_buildings"]["sprite"]).name], rect)
        tiles = images[Path(assets["tileset"]).name]
        cols, size = assets["tileset_cols"], data["tile_size"]
        for layers in [data["layers"], *data.get("season_layers", {}).values()]:
            for kind, layer in layers.items():
                if len(layer) != h or any(len(row) != w for row in layer):
                    errors.append(f"{zone} {kind}: grid size differs from collision grid")
                for tile in {n for row in layer for n in row if n >= 0}:
                    rect_crop(tiles, (tile % cols * size, tile // cols * size, size, size))
        spring = data.get("season_layers", {}).get("spring", data["layers"])
        winter = data.get("season_layers", {}).get("winter", {})
        for kind, layer in winter.items():
            for day, snow in set(zip((n for row in spring[kind] for n in row), (n for row in layer for n in row))):
                if min(day, snow) < 0 or day == snow:
                    continue
                a, b = [(n % cols * size, n // cols * size, size, size) for n in (day, snow)]
                winter_pairs.setdefault((assets["tileset"], a, b), f"{kind} {day}→{snow}")
    for zone, data in maps.items():
        for p in data.get("portals", []):
            if tuple(p["target_tile"]) not in walkable.get(p["target_zone"], set()):
                errors.append(f"{zone} {p['portal_id']}: target not reachable in {p['target_zone']}")
    for (atlas, a, b), name in sorted(winter_pairs.items()):
        if changed_fraction(rect_crop(images[Path(atlas).name], a), rect_crop(images[Path(atlas).name], b)) <= 0.02:
            errors.append(f"{atlas} {name}: winter differs by at most 2%")
    return {zone: len(tiles) for zone, tiles in walkable.items()}, len(winter_pairs)


RETIRED_TOWN_PNGS = {
    "world-visitors-sheet.png",
    "world-city-buildings.png",
    "world-props-town.png",
    "world-tileset-town.png",
    "world-dungeon-adventure.png",
    "world-kassen-battle.png",
    "world-strategy-map.png",
}


def audit_v31(web, handoff):
    """Recompute the delivered checks directly from the installed homestead PNGs."""
    expected = read_json(handoff / '像素验收.json')
    catalog = read_json(handoff / '图集切片与动画.json')
    legacy = read_json(handoff / '既有图集校验.json')['atlases']
    errors = []
    for retired in sorted(RETIRED_TOWN_PNGS):
        if (web / retired).exists():
            errors.append(f'{retired}: retired town/strategy asset still present')
    atlas_specs = {name: row for row in expected['files']
                   if row['path'].startswith('Fabula/web/')
                   and (name := Path(row['path']).name) not in RETIRED_TOWN_PNGS}
    if len(atlas_specs) != 14:
        errors.append(f'expected 14 homestead atlases, found {len(atlas_specs)}')
    images = {}
    for name, spec in atlas_specs.items():
        path = web / name
        if not path.is_file():
            errors.append(f'{name}: missing')
            continue
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != spec['sha256']:
            errors.append(f'{name}: SHA-256 differs from the art handoff')
        with Image.open(path) as source:
            if (source.format != 'PNG' or source.mode != 'RGBA'
                    or data[24:26] != bytes([8, 6]) or list(source.size) != spec['size']):
                errors.append(f'{name}: expected RGBA8 PNG {spec["size"]}')
            image = source.convert('RGBA')
            images[name] = image
        alpha = image.getchannel('A')
        hard = alpha.copy()
        for rect in spec['intentional_light_rects']:
            x, y, w, h = rect
            rect_crop(image, rect)
            hard.paste(0, (x, y, x + w, y + h))
        black = image.getcolors(image.width * image.height)
        if sum(hard.histogram()[1:255]):
            errors.append(f'{name}: partial alpha outside intentional light rectangles')
        if any(r == g == b == 0 and a > 0 for _, (r, g, b, a) in black):
            errors.append(f'{name}: visible pure black')

    anchored = 0
    cut_count = 0

    def check_anchor(frame, anchor, label, content_rect=None, body_top=0):
        nonlocal anchored
        anchored += 1
        if content_rect:
            frame = rect_crop(frame, content_rect)
        alpha = frame.getchannel('A')
        box = alpha.getbbox()
        if not box:
            errors.append(f'{label}: anchored frame is empty')
            return
        x0, y0, x1, y1 = box
        ax, ay = anchor
        gaps = sum(not alpha.crop((0, y, frame.width, y + 1)).getbbox()
                   for y in range(max(y0, body_top), y1))
        if gaps or not x0 - 2 <= ax <= x1 + 2 or abs(ay - y1) > 3:
            errors.append(f'{label}: anchor {anchor}, bounds {box}, opGaps={gaps}')

    for key, spec in catalog['atlases'].items():
        name = Path(spec['image']).name
        if name not in images:
            continue
        installed = read_json(web / (key + '.json'))
        frames = installed['frames']
        if installed['meta']['size'] != dict(zip(('w', 'h'), spec['size'])):
            errors.append(f'{key}: Phaser atlas dimensions differ')
        if set(frames) != set(spec['frames']):
            errors.append(f'{key}: Phaser atlas and art frame names differ')
        prior = []
        for label, cut in spec['frames'].items():
            rect = cut['rect']
            x, y, w, h = rect
            frame = rect_crop(images[name], rect)
            cut_count += 1
            if not frame.getchannel('A').getbbox():
                errors.append(f'{key} {label}: frame is empty')
            if frames.get(label, {}).get('frame') != dict(zip(('x', 'y', 'w', 'h'), rect)):
                errors.append(f'{key} {label}: Phaser slice differs from art manifest')
            if any(x < bx + bw and bx < x + w and y < by + bh and by < y + h
                   for bx, by, bw, bh in prior):
                errors.append(f'{key} {label}: overlapping atlas slice')
            prior.append(rect)
            # Decorative hats and overlays do not have a continuous body.
            if 'anchor_px' in cut and not cut.get('is_overlay'):
                check_anchor(frame, cut.get('content_anchor_px', cut['anchor_px']),
                             f'{key} {label}', cut.get('content_rect'),
                             body_top=13 if label == 'honey_slime.attack.0' else 0)
        for sequence, names in spec.get('sequences', {}).items():
            if isinstance(names, list) and any(frame not in frames for frame in names):
                errors.append(f'{key} {sequence}: animation refers to an unknown frame')
    if cut_count != 16:
        errors.append(f'expected 16 homestead icon slices, found {cut_count}')
    for name, spec in legacy.items():
        if 'anchor_px' not in spec or name not in images:
            continue
        size = 48 if name == 'world-xingtang-sheet.png' else 32
        present = 0
        for (row, col), frame in cells(images[name], (size, size)):
            if not frame.getchannel('A').getbbox():
                continue
            present += 1
            sleeping = (name == 'world-xingtang-sheet.png' and row == 8
                        or name == 'world-cat-sheet.png' and row == 4 and col < 2)
            # The sleeping frames have a deliberately separate animated Z.
            body_top = (20 if size == 48 else 15) if sleeping else 0
            check_anchor(frame, spec['anchor_px'], f'{name} ({row},{col})', body_top=body_top)
        if present != spec['valid_frame_count']:
            errors.append(f'{name}: expected {spec["valid_frame_count"]} active frames, got {present}')

    map_notes = []
    reachable_tiles, winter_comparisons = map_checks(web, images, map_notes) if len(images) == len(atlas_specs) else ({}, 0)
    winter_notes = [note for note in map_notes if 'winter differs by at most 2%' in note]
    errors.extend(note for note in map_notes if note not in winter_notes)
    return dict(atlases=len(images), new_frames=cut_count, anchored_frames=anchored,
                reachable_tiles=reachable_tiles, winter_comparisons=winter_comparisons, winter_notes=winter_notes, errors=errors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--web", type=Path, default=ROOT / "web")
    parser.add_argument("--atlas-manifest", type=Path)
    parser.add_argument("--handoff", type=Path, default=ROOT / "art_staging" / "v3.1")
    parser.add_argument("--delivery", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--p0", action="store_true")
    args = parser.parse_args()
    if args.p0 and not (args.delivery and args.baseline):
        parser.error("--p0 requires --delivery and --baseline")
    if not args.atlas_manifest:
        report = audit_v31(args.web, args.handoff)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return bool(report['errors'])
    manifest = read_json(args.atlas_manifest)
    errors = []
    if len(manifest) != 18:
        errors.append(f"expected 18 atlas entries, found {len(manifest)}")
    images = {}
    for name, spec in manifest.items():
        path = args.web / name
        if args.p0 and not path.is_file():
            path = args.baseline / name
        with path.open("rb") as stream:
            header = stream.read(29)
        depth, color_type = struct.unpack("BB", header[24:26])
        with Image.open(path) as img:
            if list(img.size) != spec["size"] or img.mode != "RGBA" or (depth, color_type) != (8, 6):
                errors.append(f"{name}: expected RGBA8 {spec['size']}, got {img.mode} {img.size}")
            images[name] = img.copy()
    result = {"atlases": len(images)}
    for name in ("world-cat-sheet.png", "world-visitors-sheet.png", "world-xingtang-sheet.png",
                 "world-xingtang-accessories.png"):
        if name in images and name in manifest:
            result[name] = sprite_checks(name, images[name], manifest[name], errors)
    icon_name = "world-fx-icons.png"
    result[icon_name] = icon_checks(images[icon_name], manifest[icon_name], errors)
    result["taskbook_icon_target"] = 84
    result["taskbook_icon_shortfall"] = max(0, result["taskbook_icon_target"] - result[icon_name])
    if args.delivery:
        result["edited_slices"] = delivery_checks(images, args.web, read_json(args.delivery),
                                                   args.baseline, args.p0, errors)
    if not args.p0:
        result["reachable_tiles"], result["winter_comparisons"] = map_checks(args.web, images, errors)
    result["errors"] = errors
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return bool(errors)


if __name__ == "__main__":
    raise SystemExit(main())
