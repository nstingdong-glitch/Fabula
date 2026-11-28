"""Build Fabula's four Little World maps and pixel atlases entirely offline.

Run `python scripts/build_world_assets.py` from the installation. Pillow is
required. Fabula's bundled Python is used if the calling Python has no Pillow.
Furniture and terrain are drawn at 2× pixel size. Character and icon details
are drawn at output resolution. All coordinates in the map are zero-based.

Canvas V5: use portals[].hit_rect_px = [x, y, width, height] for clicks,
hover and the outline when present; only older maps fall back to portal.tile.
The tile remains the walkable approach, separate from the pointer rectangle.
A prop linked by portal_id is visual-only. Use portal.from_zone with the V5
portal API to distinguish IDs reused across floors. Both skylight props use
anchors.skylight and its default_pose to dispatch the same activity.
"""

import json
import math
import random
import re
import subprocess
import sys
from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]

try:
    from PIL import Image, ImageDraw
except ModuleNotFoundError as error:
    runtime = ROOT / "runtime" / "python.exe"
    if (
        error.name != "PIL" or __name__ != "__main__" or not runtime.is_file()
        or Path(sys.executable).resolve() == runtime.resolve()
    ):
        raise
    raise SystemExit(subprocess.call([str(runtime), str(Path(__file__).resolve())]))


TILE_SIZE = 32
ROOM_SIZE = (16, 12)
FRAME_SIZE = (48, 48)
FRAME_FOOT = (24, 42)
TILE_FOOT = (16, 26)
FPS = 7

INK = '#4A3123'
WOOD_DARK = '#75492F'
WOOD = '#A96D43'
WOOD_HIGH = '#DDA26B'
CREAM = '#FFF3D1'
WHITE = '#FFF9F0'
GOLD = '#FFE066'
PINK = '#F6A6B2'
BLUE = '#8ECAE6'
LEAF = '#658659'
LEAF_HIGH = '#A4B875'


class Pixels:
    """A transparent canvas with inclusive, integer-coordinate pixel primitives."""

    def __init__(self, size):
        self.image = Image.new('RGBA', size)
        self.draw = ImageDraw.Draw(self.image)

    def dot(self, x, y, color):
        self.draw.point((x, y), fill=color)

    def box(self, x0, y0, x1, y1, color, edge=None):
        self.draw.rectangle((x0, y0, x1, y1), fill=color, outline=edge)

    def oval(self, x0, y0, x1, y1, color, edge=None):
        self.draw.ellipse((x0, y0, x1, y1), fill=color, outline=edge)

    def poly(self, points, color, edge=None):
        self.draw.polygon(points, fill=color, outline=edge)

    def line(self, points, color, width=1):
        self.draw.line(points, fill=color, width=width)

    def paste(self, image, x, y):
        self.image.alpha_composite(image, (x, y))


def pixel_star(canvas, x, y, color=GOLD, edge=None):
    canvas.poly([(x, y-3), (x+1, y-1), (x+3, y-1), (x+2, y+1),
                 (x+2, y+2), (x, y+1), (x-2, y+2), (x-2, y+1),
                 (x-3, y-1), (x-1, y-1)], color, edge)


def heart(canvas, x, y, color=PINK, edge=None):
    canvas.poly([(x-4, y-2), (x-2, y-4), (x, y-2), (x+2, y-4),
                 (x+4, y-2), (x+4, y), (x, y+4), (x-4, y)], color, edge)


def scaled(image):
    return image.resize((image.width * 2, image.height * 2), Image.Resampling.NEAREST)


def boards(variant):
    tile = Pixels((16, 16))
    tile.box(0, 0, 15, 15, '#DDA870')
    for y, seam, base in ((0, 5 if variant else None, '#DDA870'),
                          (8, None if variant else 11, '#D59C62')):
        tile.box(0, y, 15, y+6, base)
        tile.line([(0, y), (15, y)], '#E7B781')
        tile.line([(0, y+7), (15, y+7)], '#BC814F')
        if seam is not None:
            tile.line([(seam, y+1), (seam, y+6)], '#C38A57')
            tile.line([(seam+1, y+1), (seam+1, y+5)], '#E4AE78')
        grain = 2 if variant else 8
        tile.line([(grain, y+2), (grain+3, y+2)], '#E5AF77')
        tile.line([(grain+2, y+5), (grain+5, y+5)], '#CF965D')
        tile.dot((grain+7) % 16, y+3, '#C98E55')
        tile.dot((grain+8) % 16, y+4, '#E5AF77')
    return tile.image


def entry_stone():
    tile = Pixels((16, 16))
    tile.box(0, 0, 15, 15, '#E3BC90')
    for y, seam in ((0, 5), (8, 11)):
        tile.box(0, y, 15, y+6, '#F2D9B5')
        tile.line([(0, y), (15, y)], '#FAEAD0')
        tile.line([(seam, y+1), (seam, y+6)], '#DCB689')
        tile.dot((seam+5) % 16, y+4, '#EAD0A8')
    return tile


def wallpaper():
    tile = Pixels((16, 16))
    tile.box(0, 0, 15, 15, '#FAF2E6')
    for x in (0, 8):
        tile.box(x, 0, x+2, 15, '#F1E3CE')
        tile.line([(x+3, 0), (x+3, 15)], '#FFFAEE')
    tile.box(0, 0, 15, 0, '#BD865F')
    tile.box(0, 1, 15, 1, '#F4D4A8')
    return tile


def wainscot():
    tile = Pixels((16, 16))
    tile.box(0, 0, 15, 15, '#9A603E')
    tile.box(0, 0, 15, 4, '#F5E8D4')
    tile.box(0, 4, 15, 4, '#E2B890')
    tile.box(0, 5, 15, 5, '#B7784D')
    tile.box(0, 6, 15, 6, WOOD_DARK)
    for x in (1, 9):
        tile.box(x, 8, x+5, 12, '#BC8053', WOOD_DARK)
        tile.line([(x+1, 11), (x+1, 9), (x+4, 9)], '#D19A6A')
    tile.box(0, 14, 15, 14, '#C38D64')
    tile.box(0, 15, 15, 15, '#754B36')
    return tile


def side_wall():
    tile = Pixels((16, 16))
    tile.box(1, 0, 11, 15, '#AD714A', WOOD_DARK)
    tile.box(3, 0, 8, 15, '#EDD2A7')
    tile.box(4, 0, 4, 15, '#FFF0D3')
    tile.box(9, 0, 10, 15, '#C18C61')
    tile.box(12, 0, 12, 15, '#CA9363')
    return tile


def south_wall():
    tile = Pixels((16, 16))
    tile.box(0, 4, 15, 13, '#AB734F')
    tile.box(0, 4, 15, 8, '#E7BE8B')
    tile.box(0, 4, 15, 4, '#F5D9AB')
    tile.box(0, 8, 15, 8, '#C18B62')
    tile.box(0, 13, 15, 13, WOOD_DARK)
    tile.box(2, 10, 13, 11, '#B98157')
    return tile


def wall_corner(north):
    tile = Pixels((16, 16))
    wall = wainscot() if north else south_wall()
    tile.paste(wall.image, 0, 0)
    tile.paste(side_wall().image, 0, 0)
    tile.box(1, 3 if north else 4, 11, 10 if north else 12,
             '#E2B984', WOOD_DARK)
    tile.line([(2, 8), (2, 5), (9, 5)], '#FFE6BB')
    tile.dot(7, 8, '#A9744C')
    return tile.image


def rug_tiles():
    """Slice a continuous five-by-three rug, with periodic edge stitching."""
    rug = Pixels((80, 48))
    rug.poly([(0, 7), (6, 1), (73, 1), (79, 7), (79, 41), (73, 47),
              (6, 47), (0, 41)], '#A56B41')
    rug.poly([(0, 6), (6, 0), (73, 0), (79, 6), (79, 40), (73, 46),
              (6, 46), (0, 40)], '#E0A458')
    rug.poly([(3, 8), (8, 3), (71, 3), (76, 8), (76, 38), (71, 43),
              (8, 43), (3, 38)], CREAM)
    rug.poly([(5, 10), (10, 5), (69, 5), (74, 10), (74, 36), (69, 41),
              (10, 41), (5, 36)], '#FFF7DD', '#F2D9A3')
    for x in range(8, 74, 4):
        rug.box(x, 1, x+1, 1, '#F7CF85')
        rug.box(x, 45, x+1, 45, '#F7CF85')
    for y in range(10, 41, 4):
        rug.dot(1, y, '#F7CF85')
        rug.dot(78, y, '#F7CF85')
    for x, y, color in ((10, 10, PINK), (69, 10, BLUE),
                         (10, 36, BLUE), (69, 36, PINK)):
        pixel_star(rug, x, y, color, '#D59C71')
    motif = [(40, 16), (43, 21), (50, 22), (45, 26), (46, 31),
             (40, 28), (34, 31), (35, 26), (30, 22), (37, 21)]
    rug.poly(motif, '#F8D581', '#DFA157')
    rug.line([(33, 23), (38, 22), (40, 19)], '#FFECAC')
    for x, y in ((23, 22), (57, 23), (27, 27), (52, 27)):
        rug.poly([(x, y-2), (x+1, y), (x, y+2), (x-1, y)], '#E8BE75')
    ids = [[4, 13, 13, 13, 5], [14, 27, 3, 28, 15], [6, 22, 22, 22, 7]]
    result = {}
    for y, row in enumerate(ids):
        for x, tile_id in enumerate(row):
            sample = rug.image.crop((x*16, y*16, x*16+16, y*16+16))
            # A single floor layer carries the rug. Exposed corner pixels show wood.
            tile = boards((x + y + 5) % 2)
            tile.alpha_composite(sample)
            result.setdefault(tile_id, tile)
    return ids, result


def window_tiles():
    scene = Pixels((32, 32))
    for x in (0, 16):
        scene.paste(wallpaper().image, x, 0)
        scene.paste(wainscot().image, x, 16)
    scene.box(1, 3, 30, 28, WOOD_DARK)
    scene.box(2, 4, 29, 27, '#DEB082')
    scene.box(4, 6, 27, 26, '#ABD4D8')
    scene.box(4, 16, 27, 26, '#C1DED2')
    scene.oval(18, 8, 23, 13, '#FFF1B2')
    scene.line([(8, 11), (12, 11), (13, 10), (17, 10)], '#ECF5E6', 2)
    scene.line([(20, 15), (23, 15), (24, 14), (26, 14)], '#E9F1DE')
    scene.poly([(4, 20), (9, 17), (13, 17), (20, 22), (24, 19),
                (27, 21), (27, 26), (4, 26)], '#8EAB83')
    scene.poly([(4, 24), (10, 22), (15, 24), (22, 21), (27, 24),
                (27, 26), (4, 26)], '#77936E')
    scene.line([(11, 26), (19, 21), (24, 18)], '#D7E6DB')
    scene.box(15, 5, 16, 27, '#AC7753')
    scene.box(4, 16, 27, 17, '#D1A276')
    scene.box(15, 6, 15, 26, '#F3CA97')
    for x, sign in ((3, 1), (28, -1)):
        scene.poly([(x, 6), (x+sign*8, 6), (x+sign*5, 13),
                    (x+sign*4, 18), (x+sign*6, 23), (x, 24)], '#FFF2D7')
        scene.line([(x+sign*2, 7), (x+sign*3, 12), (x+sign*2, 18),
                    (x+sign*3, 22)], '#E9CAA6')
        scene.box(min(x, x+sign*4), 17, max(x, x+sign*4), 18, '#DFA76F')
        for dx, y in ((2, 10), (5, 8), (1, 14), (4, 22)):
            scene.dot(x+sign*dx, y, '#CE8C85')
            scene.dot(x+sign*(dx+1), y, '#A9B385')
    scene.box(0, 3, 31, 4, WOOD_DARK)
    scene.box(2, 3, 29, 3, '#E9B88A')
    scene.box(0, 27, 31, 29, '#BA7D52', WOOD_DARK)
    scene.box(1, 27, 30, 27, '#F3C991')
    return [scene.image.crop((x, y, x+16, y+16)) for y in (0, 16) for x in (0, 16)]


def wall_decorations():
    lamp = wallpaper()
    lamp.oval(3, 3, 12, 12, '#EDCAA8')
    lamp.line([(8, 6), (8, 13), (10, 13)], WOOD_DARK)
    pixel_star(lamp, 8, 7, '#FFDF8E', '#A96A3C')
    lamp.dot(8, 6, WHITE)

    clock = wallpaper()
    clock.oval(2, 3, 13, 14, '#B8794E', WOOD_DARK)
    clock.oval(3, 4, 12, 13, '#DDAB75')
    clock.oval(5, 6, 10, 11, '#FFE7BB')
    for x, y in ((6, 5), (11, 7), (4, 9), (9, 12)):
        clock.dot(x, y, WOOD_DARK)
    clock.line([(8, 7), (8, 9), (10, 9)], INK)

    garland = wallpaper()
    garland.line([(1, 5), (5, 7), (10, 7), (14, 4)], '#A27358')
    for x, y, color in ((4, 7, PINK), (8, 8, GOLD), (12, 7, BLUE)):
        garland.poly([(x-1, y), (x+2, y), (x, y+3)], color, '#BC9578')
    garland.line([(2, 7), (2, 11), (4, 13), (7, 12)], LEAF)
    for x, y in ((2, 9), (3, 11), (5, 12)):
        garland.oval(x-1, y, x+1, y+1, LEAF_HIGH)
    return [lamp.image, clock.image, garland.image]


def doorway():
    door, mat = entry_stone(), entry_stone()
    door.box(0, 3, 15, 13, WOOD_DARK)
    door.box(1, 3, 14, 12, '#D59A65')
    door.box(2, 4, 13, 10, '#B7774D', '#7E4D35')
    for x in (4, 7, 10):
        door.line([(x, 5), (x, 9)], '#CF9360')
    door.box(1, 11, 14, 11, '#F1C996')
    door.box(0, 12, 15, 13, '#C1916D')
    door.dot(11, 7, '#FFE1A1')
    mat.poly([(3, 3), (12, 3), (14, 5), (14, 12), (1, 12), (1, 5)],
             '#986346')
    mat.box(2, 5, 13, 11, '#DAA46A', '#B48053')
    pixel_star(mat, 8, 8, CREAM)
    mat.dot(4, 8, PINK)
    mat.dot(11, 8, BLUE)
    return door.image, mat.image


def build_tileset():
    sheet = Pixels((256, 192))
    rug_ids, tiles = rug_tiles()
    side = side_wall().image
    tiles.update({0: boards(0), 1: boards(1), 2: entry_stone().image,
                  8: wallpaper().image, 9: wainscot().image, 10: side,
                  11: wall_corner(True), 12: south_wall().image,
                  23: side.transpose(Image.Transpose.FLIP_LEFT_RIGHT),
                  29: wall_corner(True).transpose(Image.Transpose.FLIP_LEFT_RIGHT),
                  30: wall_corner(False),
                  31: wall_corner(False).transpose(Image.Transpose.FLIP_LEFT_RIGHT)})
    tiles.update(enumerate(window_tiles(), 16))
    tiles.update(zip((20, 21), doorway()))
    tiles.update(enumerate(wall_decorations(), 24))
    window = tall_window()
    tiles.update(enumerate((window.crop((x, y, x+16, y+16))
                            for y in (0, 16) for x in range(0, 64, 16)), 32))
    tiles.update(enumerate(upper_room_tiles(), 40))
    for tile_id, tile in tiles.items():
        sheet.paste(scaled(tile), tile_id % 8 * TILE_SIZE, tile_id // 8 * TILE_SIZE)
    return sheet.image, rug_ids


WINDOW_GLASS = [(2 + col*16, 4, 12, 24) for col in range(4)]
SKYLIGHT_GLASS = [(7, 5, 23, 21), (34, 5, 23, 21)]


def tall_window():
    window = Pixels((64, 32))
    for x in range(0, 64, 16):
        window.paste(wallpaper().image, x, 0)
        window.paste(wainscot().image, x, 16)
    window.box(0, 1, 63, 29, '#B28F75', WOOD_DARK)
    window.box(0, 2, 63, 29, WHITE)
    for x, y, w, h in WINDOW_GLASS:
        window.box(x-1, y-1, x+w, y+h, '#C1A994')
        window.box(x, y, x+w-1, y+h-1, (0, 0, 0, 0))
    for x in (15, 31, 47):
        window.line([(x, 3), (x, 28)], '#FFEBCD')
        window.dot(x, 16, '#CEAE90')
    window.box(0, 28, 63, 31, '#C28B62', WOOD_DARK)
    window.line([(0, 28), (63, 28)], '#FFEDD4')
    window.line([(0, 0), (63, 0)], '#B87F5A')
    return window.image


def shingle_pattern(canvas, x, y, w, h, *, light='#C48357', dark='#9D6143'):
    """Aligned tile pattern, painted on a local surface before applying its mask."""
    canvas.box(x, y, x+w-1, y+h-1, light)
    for row in range(0, h, 4):
        canvas.line([(x, y+row), (x+w-1, y+row)], '#D89C6A')
        if row + 3 >= h:
            continue
        canvas.line([(x, y+row+3), (x+w-1, y+row+3)], dark)
        for seam in range(2 if row % 8 else 6, w, 8):
            canvas.line([(x+seam, y+row+1), (x+seam, y+row+2)], dark)


def roof_rail(direction):
    tile = Pixels((16, 16))
    if direction == 'across':
        tile.box(0, 7, 15, 10, '#D59C6A', WOOD_DARK)
        tile.line([(0, 7), (15, 7)], '#F4CF9E')
        tile.line([(0, 13), (15, 13)], '#A9724A')
        tile.box(0, 5, 2, 14, WOOD, WOOD_DARK)
        tile.line([(0, 5), (2, 5)], '#F0C68E')
        return tile.image
    tile.box(5, 0, 9, 15, '#D59C6A', WOOD_DARK)
    tile.line([(5, 0), (5, 15)], '#F4CF9E')
    tile.line([(12, 0), (12, 15)], '#A9724A')
    tile.box(4, 8, 10, 12, WOOD, WOOD_DARK)
    tile.line([(5, 8), (9, 8)], '#F0C68E')
    return tile.image if direction == 'left' else tile.image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)


def upper_room_tiles():
    slope = wallpaper()
    slope.box(0, 0, 15, 4, '#A86E4D')
    slope.line([(0, 4), (15, 4)], '#DFAF83')
    slope.poly([(0, 5), (6, 5), (1, 15), (0, 15)], '#ECD5BB')
    slope.line([(6, 5), (1, 15)], '#F6E7D5')
    trim = wainscot()
    trim.box(0, 0, 15, 4, '#F3DEC9')
    trim.line([(0, 4), (15, 4)], '#D9AA83')
    deck = Pixels((16, 16))
    deck.box(0, 0, 15, 15, '#DFAB78')
    for y in (0, 8):
        deck.line([(0, y), (15, y)], '#F3C693')
        deck.line([(0, y+7), (15, y+7)], '#AD774F')
        deck.line([(5, y+3), (10, y+3)], '#E8B781')
        deck.dot(14, y+5, '#C08A61')
    roof = Pixels((16, 16))
    shingle_pattern(roof, 0, 0, 16, 16)
    step = Pixels((16, 16))
    step.paste(entry_stone().image, 0, 0)
    step.box(2, 3, 13, 12, '#C38E60', WOOD_DARK)
    for y in (4, 7, 10):
        step.line([(3, y), (12, y)], '#F2CA95')
        step.line([(3, y+1), (12, y+1)], '#A9714E')
    return (slope.image, trim.image, deck.image, roof.image, roof_rail('across'),
            roof_rail('left'), roof_rail('right'), step.image)


def candy_jar(canvas, x, y, colors):
    canvas.poly([(x+1, y+1), (x+5, y+1), (x+6, y+3), (x+6, y+8),
                 (x+5, y+9), (x+1, y+9), (x, y+8), (x, y+3)], '#DFF4FF', '#755C4B')
    canvas.box(x+1, y, x+5, y+1, '#AF7A54', INK)
    canvas.line([(x+1, y+3), (x+1, y+6)], WHITE)
    for dx, dy, color in zip((2, 4, 3, 5), (5, 4, 7, 7), colors):
        canvas.dot(x+dx, y+dy, color)
        canvas.dot(x+dx+1, y+dy+1, color)
    canvas.line([(x+2, y+8), (x+5, y+8)], '#9EC8D2')


def plant(canvas, x, y):
    canvas.oval(x-5, y+11, x+6, y+14, (104, 61, 39, 63))
    canvas.poly([(x-4, y+7), (x+4, y+7), (x+3, y+13),
                 (x-3, y+13)], '#CB8968', WOOD_DARK)
    canvas.box(x-4, y+7, x+4, y+8, '#EEB18D', WOOD_DARK)
    canvas.line([(x, y+9), (x, y+1)], '#546D45')
    for points in (
        [(x, y+5), (x-4, y+1), (x-6, y+1), (x-5, y+4), (x-2, y+6)],
        [(x, y+4), (x+1, y), (x+5, y-1), (x+5, y+2), (x+2, y+4)],
        [(x, y+7), (x+3, y+4), (x+6, y+4), (x+4, y+7)],
        [(x, y+4), (x-2, y-1), (x-1, y-4), (x+1, y-2), (x+2, y+1)],
    ):
        canvas.poly(points, LEAF, '#546D45')
    for dx, dy in ((-4, 2), (0, -2), (4, 0), (4, 5)):
        canvas.dot(x+dx, y+dy, LEAF_HIGH)


def bed_prop():
    bed = Pixels((32, 48))
    bed.oval(1, 29, 25, 45, (105, 60, 36, 65))
    bed.poly([(2, 36), (22, 36), (22, 43), (20, 44), (4, 44),
              (2, 42)], WOOD, WOOD_DARK)
    bed.box(3, 42, 5, 45, WOOD_DARK)
    bed.box(19, 42, 21, 45, WOOD_DARK)
    bed.poly([(2, 10), (4, 6), (7, 4), (17, 4), (20, 6), (22, 10),
              (22, 40), (2, 40)], '#CE925E', WOOD_DARK)
    bed.line([(4, 10), (5, 7), (8, 6), (16, 6), (19, 8)], '#F8CD98')
    bed.poly([(4, 13), (6, 10), (18, 10), (20, 13), (20, 24),
              (4, 24)], '#FFFFE9', '#A77859')
    bed.oval(7, 12, 17, 21, '#FFF1D9', '#D8B593')
    bed.oval(6, 14, 9, 19, '#D8A371', '#A77859')
    bed.oval(15, 14, 18, 19, '#D8A371', '#A77859')
    bed.oval(8, 13, 16, 20, '#F6DBB2')
    bed.dot(10, 16, INK)
    bed.dot(14, 16, INK)
    bed.line([(11, 18), (12, 17), (13, 18)], WOOD_DARK)
    bed.poly([(3, 21), (6, 20), (18, 20), (21, 22), (22, 36),
              (20, 40), (5, 40), (2, 37)], '#F2CB7E', '#A77649')
    bed.poly([(4, 24), (7, 24), (10, 23), (17, 24), (20, 27),
              (20, 34), (17, 36), (5, 36)], '#FFDF98')
    bed.line([(4, 22), (8, 22), (11, 21), (17, 22), (19, 23)], '#FFF1B9', 2)
    for x, y in ((7, 28), (16, 29), (12, 35)):
        pixel_star(bed, x, y, '#FFF6CC')
    for x in range(5, 20, 3):
        bed.dot(x, 38, '#FFF1B9')
    bed.box(23, 14, 30, 22, WOOD, WOOD_DARK)
    bed.box(23, 13, 31, 16, WOOD_HIGH, WOOD_DARK)
    bed.line([(24, 18), (28, 18)], '#D79963')
    bed.dot(26, 19, CREAM)
    candy_jar(bed, 24, 4, (PINK, GOLD, BLUE, GOLD))
    bed.dot(27, 9, WHITE)
    return bed.image


def window_nook_prop():
    nook = Pixels((48, 32))
    nook.oval(1, 16, 28, 30, (105, 60, 36, 62))
    nook.poly([(2, 22), (4, 16), (8, 11), (15, 10), (21, 12),
               (24, 17), (27, 22), (26, 26), (23, 29), (6, 29), (2, 26)],
              '#B87950', WOOD_DARK)
    nook.poly([(4, 22), (6, 16), (10, 13), (15, 12), (20, 14),
               (22, 20), (25, 23), (22, 26), (7, 26)], '#E1AE78')
    nook.poly([(6, 19), (10, 14), (16, 13), (20, 16), (20, 20),
               (16, 21), (9, 23)], '#F2CE9F')
    nook.line([(7, 23), (11, 24), (17, 23), (22, 22)], '#C49169')
    nook.poly([(8, 15), (14, 13), (18, 14), (17, 19), (11, 20),
               (8, 18)], '#FFF0D2', '#D0A47F')
    nook.line([(9, 16), (14, 15), (16, 15)], WHITE)
    plant(nook, 40, 9)
    nook.oval(27, 21, 40, 31, (105, 60, 36, 54))
    nook.line([(29, 24), (29, 28)], WOOD_DARK, 2)
    nook.line([(37, 24), (37, 28)], WOOD_DARK, 2)
    nook.oval(26, 18, 40, 26, WOOD, WOOD_DARK)
    nook.oval(26, 17, 40, 24, '#DEAC77', WOOD_DARK)
    nook.oval(29, 18, 37, 22, WHITE, '#C79473')
    nook.poly([(31, 19), (34, 18), (36, 20), (33, 21)], '#C38446')
    nook.dot(33, 19, '#F9D595')
    nook.poly([(37, 26), (44, 25), (46, 28), (39, 30)], '#7C9E9F', '#596E67')
    nook.line([(39, 29), (44, 28)], CREAM)
    nook.poly([(40, 24), (45, 23), (47, 25), (42, 26)], '#C78081', '#946454')
    nook.dot(44, 24, GOLD)
    return nook.image


def tea_bar_prop():
    bar = Pixels((48, 32))
    bar.oval(0, 21, 46, 31, (105, 60, 36, 65))
    bar.box(2, 16, 44, 27, '#BD895E', WOOD_DARK)
    bar.box(3, 17, 43, 24, '#E4BD8D')
    for x in (5, 18, 31):
        bar.box(x, 18, x+10, 24, '#F4D7AD', '#C5936A')
        bar.line([(x+1, 21), (x+1, 19), (x+8, 19)], '#FFEBCC')
        bar.dot(x+5, 22, '#AB754C')
    bar.box(3, 26, 43, 27, '#A06B4A')
    bar.poly([(4, 10), (42, 10), (46, 15), (46, 17), (1, 17),
              (1, 14)], '#CE996A', WOOD_DARK)
    bar.line([(2, 14), (43, 14)], '#F4D4A7')
    bar.box(2, 15, 45, 16, '#E4B68C')
    for x, y, colors in ((4, 4, (PINK, '#EA839F', WHITE, PINK)),
                         (11, 3, (BLUE, '#B3DBF3', WHITE, BLUE)),
                         (18, 4, (GOLD, '#FABB54', WHITE, GOLD))):
        candy_jar(bar, x, y, colors)

    bar.oval(25, 5, 36, 14, (171, 209, 210, 170), '#718989')
    bar.oval(26, 6, 35, 13, '#D9E8DE')
    bar.box(27, 10, 31, 12, '#E59088', '#C2756E')
    bar.line([(27, 10), (30, 10)], WHITE)
    bar.dot(29, 9, '#C85466')
    bar.line([(32, 12), (34, 11)], '#B47741')
    bar.line([(26, 9), (28, 7), (30, 7)], WHITE)
    bar.box(25, 13, 36, 14, '#9E7C60', WOOD_DARK)
    bar.dot(30, 4, '#987457')

    bar.oval(40, 8, 46, 12, '#D8A273', WOOD_DARK)
    bar.poly([(38, 11), (35, 8), (37, 8), (40, 10), (39, 12)], WOOD, WOOD_DARK)
    bar.oval(38, 7, 43, 13, '#935E42', WOOD_DARK)
    bar.line([(39, 9), (41, 8)], '#D6A376')
    bar.dot(40, 6, '#A56C46')
    bar.line([(38, 6), (37, 5), (38, 3), (37, 2)], '#FFF6E5')
    bar.line([(31, 26), (30, 30)], WOOD_DARK, 2)
    bar.line([(39, 26), (40, 30)], WOOD_DARK, 2)
    bar.line([(31, 29), (39, 29)], WOOD)
    bar.oval(28, 22, 42, 27, '#B97C52', WOOD_DARK)
    bar.oval(29, 21, 41, 25, '#EDBA85', WOOD_DARK)
    bar.line([(32, 23), (37, 22)], '#FFE1AF')
    return bar.image


def monitor(desk, x, y, tint):
    desk.box(x+4, y+10, x+6, y+13, '#916C5D', INK)
    desk.box(x+2, y+13, x+8, y+13, '#8F6D5D')
    desk.box(x, y, x+11, y+10, '#946C57', INK)
    desk.box(x+1, y+1, x+10, y+8, tint)
    desk.box(x+1, y+1, x+10, y+2, '#6E777B')
    desk.box(x+3, y+3, x+7, y+4, '#FFF0CA')
    desk.dot(x+3, y+5, '#FFF0CA')
    desk.box(x+5, y+6, x+9, y+7, BLUE)
    desk.dot(x+9, y+8, BLUE)
    desk.dot(x+10, y+9, '#E2D38E')


def computer_desk_prop():
    desk = Pixels((48, 32))
    desk.oval(0, 20, 47, 30, (105, 60, 36, 63))
    desk.box(2, 15, 5, 26, WOOD, WOOD_DARK)
    desk.box(34, 15, 44, 26, WOOD, WOOD_DARK)
    desk.box(35, 17, 43, 20, '#CB9769', '#915D41')
    desk.box(35, 21, 43, 24, '#CB9769', '#915D41')
    desk.dot(39, 18, CREAM)
    desk.dot(39, 22, CREAM)
    desk.poly([(3, 10), (42, 10), (46, 14), (46, 17), (1, 17),
               (1, 13)], '#DBA676', WOOD_DARK)
    desk.line([(2, 14), (44, 14)], '#F9D5A1')
    desk.box(2, 16, 45, 16, '#AE714C')
    monitor(desk, 5, 2, '#A9BEC4')
    monitor(desk, 18, 1, '#C2ABB2')
    desk.box(12, 14, 28, 15, '#DACABB', '#896D5C')
    desk.line([(14, 14), (26, 14)], '#FFF1DA')
    candy_jar(desk, 33, 4, (PINK, BLUE, GOLD, BLUE))
    desk.oval(40, 12, 46, 14, WOOD, WOOD_DARK)
    desk.line([(43, 12), (43, 6), (41, 3)], WOOD_DARK)
    desk.poly([(39, 3), (43, 3), (45, 6), (37, 6)], '#FFD782', WOOD_DARK)
    desk.line([(38, 6), (44, 6)], '#FFF0B5')
    desk.box(30, 14, 38, 16, '#FEEDCE', '#965E52')
    desk.line([(32, 15), (36, 15)], '#CE9F82')
    desk.dot(37, 14, '#C37576')

    desk.line([(19, 25), (19, 29)], WOOD_DARK, 2)
    desk.line([(14, 30), (19, 28), (23, 30)], WOOD_DARK)
    desk.dot(15, 31, '#846958')
    desk.dot(23, 31, '#846958')
    desk.oval(12, 20, 25, 26, '#BB815A', WOOD_DARK)
    desk.oval(12, 19, 25, 24, '#F1C698', WOOD_DARK)
    desk.poly([(12, 23), (14, 21), (23, 21), (25, 23), (24, 28),
               (14, 28)], '#D99C76', WOOD_DARK)
    desk.line([(14, 25), (15, 23), (22, 23)], '#F1C4A5')
    desk.dot(18, 25, '#FFEACF')
    return desk.image


def art_easel_prop():
    art = Pixels((32, 32))
    art.oval(0, 24, 31, 31, (105, 60, 36, 64))
    for start, end in (((10, 1), (3, 30)), ((11, 3), (17, 30)), ((11, 9), (13, 26))):
        art.line([start, end], WOOD_DARK, 3)
        art.line([start, end], WOOD_HIGH)
    art.box(2, 7, 18, 21, '#E6B887', WOOD_DARK)
    art.box(3, 8, 17, 19, '#FFF2DB', '#CE9C75')
    art.poly([(4, 18), (7, 14), (11, 17), (15, 13), (16, 16),
              (16, 18)], '#ADC296')
    art.oval(6, 11, 9, 14, '#F4D28B')
    art.line([(11, 11), (14, 11), (15, 12)], '#B5CFD0')
    art.box(1, 20, 19, 21, '#BC7C53', WOOD_DARK)
    art.line([(3, 20), (17, 20)], '#F1BD85')
    art.box(19, 18, 30, 28, '#C88D61', WOOD_DARK)
    art.box(20, 20, 29, 23, '#DAA77B', '#A77454')
    art.box(20, 24, 29, 27, '#DAA77B', '#A77454')
    pixel_star(art, 23, 23, GOLD)
    art.dot(27, 26, BLUE)
    art.dot(27, 21, PINK)
    art.poly([(19, 16), (28, 16), (31, 18), (19, 19)], '#F1BF8C', WOOD_DARK)
    art.oval(20, 13, 28, 17, '#DDAE79', '#926B51')
    for x, y, color in ((21, 15, PINK), (23, 14, BLUE), (25, 14, CREAM), (27, 15, LEAF)):
        art.dot(x, y, color)
    art.line([(25, 16), (29, 12), (29, 11)], WOOD_DARK)
    return art.image


def wall_poster_prop():
    poster = Pixels((32, 16))
    poster.line([(8, 6), (15, 0), (22, 6)], '#805842')
    poster.dot(15, 0, GOLD)
    poster.box(2, 3, 30, 15, (88, 55, 39, 65))
    poster.box(1, 2, 29, 14, WOOD, WOOD_DARK)
    poster.box(2, 3, 28, 13, '#E3AC77')
    poster.box(3, 4, 27, 12, '#FFF1D9', '#BC875C')
    poster.box(5, 6, 11, 10, '#E2C5AD')
    pixel_star(poster, 8, 8, '#E1A753')
    poster.box(14, 6, 25, 7, '#B98467')
    poster.line([(14, 9), (24, 9)], '#CFAE92')
    poster.line([(14, 10), (21, 10)], '#E0C6AA')
    return poster.image


# Atlas origin, room tile origin, artist's floor-contact line (output pixels).
def bookshelf_prop():
    shelf = Pixels((64, 48))
    shelf.oval(1, 36, 62, 47, (83, 49, 32, 78))
    shelf.box(2, 4, 61, 43, '#B58056', WOOD_DARK)
    shelf.box(3, 5, 60, 41, '#86583D')
    book_colors = ('#BBC095', '#E0A19A', '#84A9AC', '#F2C789', '#A48499', '#D79268')
    for row, bottom in enumerate((17, 29, 40)):
        for column, start in enumerate((5, 24, 43)):
            x = start
            for index, (width, height) in enumerate(((3, 8), (4, 9), (2, 7), (3, 10), (4, 6))):
                color = book_colors[(index+2*column+row) % len(book_colors)]
                shelf.box(x, bottom-height, x+width-1, bottom, color, '#6E523E')
                shelf.line([(x, bottom-height), (x+width-1, bottom-height)], '#F4D8AF')
                if width >= 3:
                    shelf.dot(x+1, bottom-3, '#FFF0CA')
                x += width
        shelf.box(2, bottom+1, 61, bottom+2, '#D09A69', WOOD_DARK)
        shelf.line([(3, bottom+1), (60, bottom+1)], '#EAC08D')
    for x in (2, 21, 40, 59):
        shelf.box(x, 5, x+2, 43, '#C48B5E', WOOD_DARK)
        shelf.line([(x+1, 6), (x+1, 40)], '#DDAD7E')
    shelf.box(0, 3, 63, 6, '#DEA877', WOOD_DARK)
    shelf.line([(1, 3), (62, 3)], '#F4D3A2')
    shelf.box(2, 42, 61, 45, '#BC8051', WOOD_DARK)
    shelf.line([(3, 42), (60, 42)], '#E6B98B')
    shelf.box(3, 45, 6, 46, WOOD_DARK)
    shelf.box(57, 45, 60, 46, WOOD_DARK)
    return shelf.image


def kitchen_prop(baking):
    kitchen = Pixels((32, 32))
    kitchen.oval(0, 21, 31, 31, (85, 53, 37, 63))
    kitchen.box(1, 12, 30, 28, '#CF9A70', WOOD_DARK)
    kitchen.box(2, 14, 11, 26, '#E6B88C', WOOD_DARK)
    kitchen.box(3, 17, 10, 24, '#F1CFA4', '#B98A64')
    kitchen.dot(8, 21, '#946548')
    kitchen.box(12, 12, 29, 28, '#AD7C67', WOOD_DARK)
    kitchen.box(13, 14, 28, 17, '#F1D4B0', '#996C53')
    for x in (16, 20, 24):
        kitchen.dot(x, 15, INK)
    kitchen.dot(27, 15, '#FFDC8F' if baking else '#9E9380')
    kitchen.box(14, 18, 27, 26, '#5B4943', INK)
    kitchen.box(15, 19, 26, 25, '#EE9D53' if baking else '#78625F')
    kitchen.line([(16, 20), (25, 20)], '#FFE5A0' if baking else '#AB8B7F')
    kitchen.line([(16, 24), (25, 24)], '#BF7144' if baking else '#5E5150')
    if baking:
        kitchen.oval(16, 21, 24, 24, '#A95246', '#B46A3F')
        kitchen.line([(17, 22), (23, 22)], '#FFF1AE')
        kitchen.dot(19, 22, '#DF7668')
    kitchen.poly([(4, 8), (27, 8), (31, 11), (31, 13), (0, 13), (0, 11)], '#E8BD95', WOOD_DARK)
    kitchen.line([(2, 12), (29, 12)], '#FBE1BD')
    for x in (14, 23):
        kitchen.oval(x-2, 9, x+3, 11, '#84695E', '#654B40')
        kitchen.dot(x, 10, '#AA8B76')
    kitchen.box(3, 7, 9, 10, '#EFCC9D', '#AA7F5C')
    kitchen.line([(4, 7), (4, 3), (6, 1)], '#885A3F', 2)
    kitchen.line([(7, 8), (9, 5), (9, 2)], '#9B6B48')
    kitchen.line([(3, 28), (28, 28)], '#A16B4D')
    return kitchen.image


def low_nook_prop():
    nook = Pixels((48, 16))
    existing = window_nook_prop()
    nook.paste(existing.crop((0, 12, 28, 28)), 0, 0)
    nook.paste(existing.crop((26, 16, 48, 32)), 26, 0)
    nook.line([(3, 14), (8, 15), (21, 15), (25, 13)], '#B98056')
    nook.box(40, 2, 45, 6, '#CF956F', WOOD_DARK)
    nook.poly([(42, 3), (39, 1), (41, 0), (43, 1), (46, 0), (46, 2),
               (44, 3)], LEAF, '#5C7853')
    return nook.image


def skylight_prop(outer=False):
    if outer:
        frame = Pixels((48, 16))
        frame.poly([(4, 4), (42, 3), (47, 11), (45, 14), (3, 14), (0, 11)], '#BD8961', WOOD_DARK)
        frame.poly([(7, 5), (40, 5), (43, 10), (41, 11), (5, 11)], '#8FABAD', '#66858B')
        frame.line([(10, 6), (37, 6)], '#DAE4D4')
        frame.line([(23, 5), (22, 11)], WHITE)
        frame.line([(3, 12), (44, 12)], '#F8DEC2')
        return frame.image
    frame = Pixels((64, 32))
    frame.box(0, 0, 63, 31, '#F0DFC8')
    frame.poly([(0, 0), (8, 0), (3, 31), (0, 31)], '#BB825C', WOOD_DARK)
    frame.poly([(55, 0), (63, 0), (63, 31), (60, 31)], '#BB825C', WOOD_DARK)
    frame.box(3, 2, 60, 29, '#C48D66', WOOD_DARK)
    frame.box(5, 3, 58, 27, '#FFF2DC', '#AE8369')
    for x, y, w, h in SKYLIGHT_GLASS:
        frame.box(x-1, y-1, x+w, y+h, '#BFA18A')
        frame.box(x, y, x+w-1, y+h-1, (0, 0, 0, 0))
    frame.box(3, 28, 60, 30, '#D6A77F', WOOD_DARK)
    frame.line([(4, 28), (59, 28)], '#FAE2C1')
    return frame.image


def stargazing_mat():
    mat = Pixels((64, 16))
    mat.poly([(2, 4), (7, 1), (58, 1), (62, 4), (62, 12), (57, 15),
              (7, 15), (1, 11)], '#BDB0BD', '#816676')
    mat.poly([(3, 5), (8, 2), (55, 2), (60, 5), (60, 11), (56, 13),
              (8, 13), (3, 10)], '#E7D6D8', '#D7B9C1')
    for x, y in ((16, 8), (31, 7), (47, 9)):
        pixel_star(mat, x, y, '#F8E8B8')
        mat.dot(x+6, y+1, '#C7A8B2')
    mat.oval(5, 2, 14, 8, '#FFF2D6', '#CFABB3')
    mat.oval(50, 3, 59, 9, '#FFF2D6', '#CFABB3')
    return mat.image


def attic_prop():
    cabinet = Pixels((32, 32))
    cabinet.box(5, 1, 26, 14, '#EBD3B4', WOOD_DARK)
    cabinet.box(6, 2, 25, 12, WHITE, '#B6896B')
    cabinet.box(8, 3, 23, 10, '#ACC7C8', '#93B0B5')
    cabinet.line([(9, 9), (10, 4)], '#D8E4D8')
    cabinet.line([(15, 2), (15, 11)], CREAM)
    cabinet.box(4, 13, 27, 15, '#DBA77F', WOOD_DARK)
    cabinet.box(5, 16, 24, 27, '#C78F61', WOOD_DARK)
    for y in (17, 22):
        cabinet.box(6, y, 23, y+3, '#E3AF82', '#AC7656')
        cabinet.dot(14, y+1, CREAM)
    cabinet.box(4, 15, 25, 17, '#EDBF90', '#986646')
    cabinet.oval(17, 25, 31, 31, '#C19FAD', '#86656D')
    cabinet.oval(18, 25, 29, 29, '#E5C9CA')
    pixel_star(cabinet, 25, 27, '#F7E2B6')
    return cabinet.image


def stair_prop(up):
    stairs = Pixels((16, 32))
    stairs.poly([(3, 1), (13, 1), (15, 27), (14, 30), (2, 30), (0, 27)], '#A06B45', WOOD_DARK)
    for index, y in enumerate(range(4, 28, 3)):
        depth = index if up else 7 - index
        edge = 2 if depth > 3 else 3
        stairs.box(edge, y, 15-edge, y+1, '#D5A073' if up else '#B78361')
        stairs.line([(edge, y), (15-edge, y)], '#F2C799')
        stairs.line([(edge, y+2), (15-edge, y+2)], '#886045')
    for x in (1, 14):
        stairs.line([(x, 6), (x, 29)], '#694633', 2)
        stairs.line([(x, 6), (x, 26)], '#D29E74')
    stairs.box(5, 28, 10, 29, '#E5BA88')
    return stairs.image


def ladder_prop(hatch=False):
    ladder = Pixels((16, 32))
    if hatch:
        ladder.box(1, 2, 14, 25, '#CD9463', WOOD_DARK)
        ladder.box(3, 4, 12, 23, '#755843', '#563728')
        ladder.line([(1, 3), (13, 3)], '#F3C997')
    ladder.poly([(3, 2), (5, 2), (6, 28), (4, 29)], '#CA925D', WOOD_DARK)
    ladder.poly([(10, 2), (12, 2), (13, 28), (11, 29)], '#CA925D', WOOD_DARK)
    for y in range(5, 26, 4):
        shift = int(y > 16)
        ladder.box(4+shift, y, 11+shift, y+1, '#E8BA87', WOOD_DARK)
        ladder.line([(5+shift, y), (10+shift, y)], '#F4CE98')
    return ladder.image


def quilt_prop(full):
    rack = Pixels((48, 32))
    rack.oval(2, 25, 46, 31, (93, 53, 31, 67))
    for x in (5, 41):
        rack.line([(x, 5), (x, 27)], WOOD_DARK, 4)
        rack.line([(x, 5), (x, 26)], WOOD_HIGH, 2)
        rack.poly([(x, 24), (x-4, 29), (x-1, 29), (x+1, 27),
                   (x+4, 29), (x+5, 28), (x+2, 24)], WOOD, WOOD_DARK)
        rack.oval(x-2, 2, x+2, 6, '#D9A16F', WOOD_DARK)
    rack.line([(5, 7), (41, 7)], WOOD_DARK, 3)
    rack.line([(6, 6), (40, 6)], '#F1BD89')
    rack.line([(6, 12), (41, 12)], WOOD, 2)
    if full:
        rack.poly([(9, 8), (17, 7), (35, 8), (39, 10), (39, 25), (35, 27),
                   (28, 26), (21, 28), (15, 27), (8, 27)], '#F0CC81', '#A77750')
        rack.poly([(10, 10), (18, 9), (37, 11), (37, 23), (33, 25),
                   (27, 24), (20, 26), (10, 25)], '#FFE5A7')
        rack.line([(10, 10), (18, 9), (36, 10)], '#FFF3CD')
        rack.line([(12, 24), (13, 15), (12, 12)], '#E4B675')
        for x, y in ((17, 15), (27, 19), (33, 14), (17, 23)):
            pixel_star(rack, x, y, '#FFF9D6')
    return rack.image


def roof_bench():
    bench = Pixels((32, 32))
    bench.oval(0, 21, 31, 30, (107, 67, 46, 61))
    for x in (3, 27):
        bench.line([(x, 12), (x, 27)], WOOD_DARK, 3)
        bench.line([(x+1, 22), (x+1, 26)], WOOD_HIGH)
    bench.box(1, 9, 30, 17, '#C8895B', WOOD_DARK)
    bench.line([(2, 10), (29, 10)], '#EAB586')
    bench.line([(2, 14), (29, 14)], '#965D42')
    bench.poly([(4, 17), (27, 17), (31, 22), (30, 24), (1, 24),
                (0, 21)], '#DCA376', WOOD_DARK)
    bench.line([(2, 22), (29, 22)], '#F6CDA0')
    bench.oval(7, 16, 18, 21, '#F4DAC2', '#BA8D77')
    return bench.image


def horizon_prop():
    horizon = Pixels((256, 16))
    for x in range(-8, 256, 17):
        height = 5 + (x * 11) % 9
        horizon.oval(x, 16-height, x+26, 21, '#91AA9C')
        horizon.oval(x+6, 18-height, x+20, 20, '#A3B5A1')
    horizon.box(0, 14, 255, 15, '#849B85')
    return horizon.image


def pack_props(size, art):
    sheet = Pixels(size)
    rectangles = {}
    occupied = []
    for name, native, (x, y) in art:
        sprite = scaled(native)
        w, h = sprite.size
        if (x < 0 or y < 0 or x+w > sheet.image.width or y+h > sheet.image.height
                or any(x < right and x+w > left and y < bottom and y+h > top
                       for left, top, right, bottom in occupied)):
            raise ValueError(f'Invalid or overlapping furniture atlas slice: {name}')
        sheet.paste(sprite, x, y)
        occupied.append((x, y, x+w, y+h))
        rectangles[name] = [x, y, w, h]
    return sheet.image, rectangles


def build_props():
    return pack_props((512, 384), (
        ('bed', bed_prop(), (0, 0)),
        ('window_nook_v1', window_nook_prop(), (64, 0)),
        ('tea_bar', tea_bar_prop(), (160, 0)),
        ('computer_desk', computer_desk_prop(), (64, 64)),
        ('art_easel', art_easel_prop(), (160, 64)),
        ('wall_poster_slot', wall_poster_prop(), (224, 64)),
        ('bookshelf', bookshelf_prop(), (288, 0)),
        ('kitchen_oven_idle', kitchen_prop(False), (416, 0)),
        ('kitchen_oven_baking', kitchen_prop(True), (416, 64)),
        ('window_nook', low_nook_prop(), (0, 128)),
        ('skylight_window', skylight_prop(), (96, 128)),
        ('skylight', stargazing_mat(), (224, 128)),
        ('attic_corner', attic_prop(), (352, 128)),
        ('stairs_up', stair_prop(True), (416, 128)),
        ('stairs_down', stair_prop(False), (448, 128)),
        ('ladder_up', ladder_prop(), (480, 128)),
        ('skylight_outer', skylight_prop(outer=True), (0, 192)),
        ('quilt_rack_empty', quilt_prop(False), (96, 192)),
        ('quilt_rack_full', quilt_prop(True), (192, 192)),
        ('rooftop_bench', roof_bench(), (288, 192)),
        ('ladder_down', ladder_prop(hatch=True), (352, 192)),
        ('roof_horizon', horizon_prop(), (0, 256)),
    ))


PALETTE_XINGTANG = {
    'outline': INK, 'skin': '#FFE8D6', 'skin_blush': '#FFB2A6',
    'hair_light': '#FFF3DD', 'hair_base': '#F7DAB4', 'hair_shade': '#DFB182',
    'ear_tip': '#D69D6B', 'ear_root': '#F5D6B0', 'tail_shade': '#E3B686',
    'eye_dark': '#7A421D', 'eye_amber': '#D9822B', 'eye_gold': '#FFD966',
    'shirt_base': '#F8EAD8', 'shirt_shade': '#E2CCB5', 'dress_base': '#A66A3E',
    'dress_shade': '#7D4B28', 'apron_base': WHITE, 'apron_shade': '#EBE0D0',
    'candy_pink': PINK, 'candy_blue': BLUE, 'candy_yellow': GOLD,
    'sock': '#F5EBDC', 'slipper': '#F6C86E', 'slipper_shade': '#E0A84B',
    'jar_glass': (223, 244, 255, 210), 'jar_cork': '#9C6644',
}
P = PALETTE_XINGTANG


def dog_ear(sprite, x, y, side, lift=0):
    shape = ((0, 0), (3, 1), (4, 5), (6, 8), (6, 11), (4, 13),
             (1, 13), (-1, 11), (-1, 6))
    sprite.poly([(x+side*dx, y+dy+(lift if dy >= 5 else 0)) for dx, dy in shape],
                P['ear_root'], INK)
    sprite.poly([(x+side*dx, y+dy+lift) for dx, dy in
                 ((1, 7), (4, 7), (5, 9), (5, 11), (3, 12), (1, 12), (0, 10))],
                P['ear_tip'])
    sprite.line([(x+side, y+2), (x+side*2, y+4), (x+side*2, y+6+lift)],
                P['hair_light'])
    sprite.dot(x+side*4, y+10+lift, '#E6B181')


def dog_tail(sprite, x, y, swing, side=1):
    points = ((0, 5), (4, 5), (7, 2), (8, -2), (11, -3), (10, 0),
              (12, 2), (11, 6), (8, 9), (4, 10), (0, 9))
    sprite.poly([(x+side*dx, y+dy+(swing if dx >= 7 else 0)) for dx, dy in points],
                P['ear_root'], INK)
    sprite.line([(x+side, y+8), (x+side*4, y+8),
                 (x+side*7, y+7+swing), (x+side*10, y+4+swing)], P['tail_shade'], 2)
    sprite.line([(x+side*5, y+5), (x+side*7, y+3+swing),
                 (x+side*8, y+1+swing)], P['hair_light'])


def star_clip(sprite, x, y):
    clip = Pixels((11, 11))
    clip.box(0, 3, 4, 5, '#E9BD71', P['jar_cork'])
    clip.poly([(5, 2), (8, 2), (10, 4), (10, 8), (8, 10), (4, 9),
               (3, 7), (3, 4)], P['jar_glass'], '#8D654D')
    clip.poly([(4, 1), (8, 0), (9, 2), (5, 3), (4, 2)], '#DBAE72', P['jar_cork'])
    clip.line([(5, 1), (7, 1)], '#F7D28E')
    clip.line([(4, 5), (4, 7)], WHITE)
    for dx, dy, color in ((6, 5, GOLD), (8, 6, PINK), (6, 8, BLUE)):
        clip.dot(dx, dy-1, color)
        clip.box(dx-1, dy, dx+1, dy, color)
        clip.dot(dx, dy+1, color)
    sprite.paste(clip.image, x, y)


def amber_eye(sprite, x, y, expression):
    if expression in ('blink', 'smile'):
        bend = 1 if expression == 'blink' else -1
        sprite.line([(x-2, y), (x-1, y+bend), (x+1, y+bend), (x+2, y)], INK)
    elif expression == 'smug':
        sprite.line([(x-3, y-1), (x-1, y), (x+2, y), (x+3, y-1)], INK)
        sprite.line([(x-1, y+1), (x+1, y+1)], P['eye_dark'])
        sprite.dot(x, y+2, P['eye_amber'])
        sprite.dot(x+1, y+2, P['eye_gold'])
    else:
        sprite.poly([(x-3, y), (x-2, y-2), (x+1, y-2), (x+3, y),
                     (x+2, y+3), (x-1, y+3), (x-2, y+2)], P['eye_dark'], INK)
        sprite.box(x-1, y+1, x+1, y+2, P['eye_amber'])
        sprite.line([(x-1, y+2), (x+1, y+2)], P['eye_gold'])
        sprite.dot(x-1, y-1, '#FFFFFF')
        sprite.dot(x+1, y+1, P['eye_gold'])
        if expression == 'star':
            sprite.dot(x, y-1, P['eye_gold'])
            sprite.line([(x-1, y), (x+1, y)], P['eye_gold'])


def fringe(sprite):
    sprite.poly([(13, 8), (16, 4), (21, 2), (29, 2), (33, 4), (36, 9),
                 (36, 15), (33, 18), (31, 17), (29, 14), (29, 18),
                 (25, 17), (21, 13), (20, 10), (19, 15), (16, 15),
                 (14, 19), (11, 18), (12, 13)], P['hair_base'], INK)
    sprite.poly([(15, 9), (18, 5), (22, 4), (19, 7), (18, 12),
                 (15, 14), (16, 11)], P['hair_light'])
    sprite.poly([(23, 4), (29, 4), (32, 6), (32, 9), (27, 7), (25, 8)], P['hair_light'])
    sprite.line([(21, 6), (22, 11), (25, 15), (27, 16)], P['hair_shade'])
    sprite.line([(25, 8), (26, 11), (28, 13)], '#ECD0AC')
    sprite.line([(34, 9), (34, 13), (33, 15)], P['hair_shade'])


def front_head(expression, ear_lift, headphones=False):
    head = Pixels(FRAME_SIZE)
    head.poly([(13, 5), (20, 2), (29, 2), (35, 6), (37, 13), (37, 20),
               (35, 24), (32, 26), (17, 26), (12, 24), (10, 20), (11, 10)],
              P['hair_shade'], INK)
    dog_ear(head, 11, 8, -1, -ear_lift)
    dog_ear(head, 36, 8, 1, ear_lift)
    head.poly([(16, 12), (21, 9), (28, 9), (33, 12), (35, 18),
               (34, 22), (31, 25), (25, 27), (20, 26), (15, 23), (13, 19)],
              P['skin'], '#9B6853')
    head.line([(18, 12), (23, 11), (28, 12)], '#F3C9AB')
    fringe(head)
    head.poly([(12, 16), (14, 15), (14, 20), (16, 23), (18, 23),
               (17, 25), (14, 24), (11, 22)], P['hair_base'], '#9B6A4F')
    head.poly([(35, 16), (36, 19), (35, 23), (32, 25), (30, 24),
               (33, 22), (34, 17)], P['hair_base'], '#9B6A4F')
    head.dot(14, 21, P['hair_light'])
    head.dot(34, 21, P['hair_light'])
    if expression == 'pout':
        head.oval(14, 20, 20, 24, P['skin_blush'])
        head.oval(28, 20, 34, 24, P['skin_blush'])
        for x, y in ((16, 22), (18, 23), (30, 23), (32, 22)):
            head.line([(x, y), (x, y+1)], '#F09187')
        head.line([(23, 24), (24, 23), (25, 24)], '#9A624F')
    else:
        head.line([(15, 22), (17, 22)], P['skin_blush'])
        head.line([(31, 22), (33, 22)], P['skin_blush'])
        if expression == 'star':
            head.poly([(22, 22), (26, 22), (25, 24), (23, 24)], '#BD6B59')
            head.dot(24, 24, PINK)
        elif expression == 'confused':
            head.oval(23, 22, 25, 24, '#C47B68')
        else:
            head.line([(22, 23), (23, 24), (25, 24), (27, 22 if expression == 'smug' else 23)],
                      '#9F6050')
    amber_eye(head, 19, 17 if expression == 'pout' else 18, expression)
    amber_eye(head, 29, 17 if expression in ('confused', 'pout') else 18,
              'blink' if expression == 'confused' else expression)
    if headphones:
        head.line([(10, 14), (11, 8), (15, 4), (19, 2), (28, 2),
                   (33, 4), (37, 8), (38, 14)], '#8C634C', 2)
        head.line([(13, 6), (19, 3), (28, 3), (34, 6)], '#E4BC94')
        for x in (8, 35):
            head.oval(x, 12, x+5, 20, P['shirt_shade'], INK)
            head.oval(x+1, 13, x+4, 18, '#E2B68D')
            head.dot(x+2, 15, P['hair_light'])
    star_clip(head, 27, 3)
    return head.image


def back_head(ear_lift):
    head = Pixels(FRAME_SIZE)
    dog_ear(head, 11, 8, -1, -ear_lift)
    dog_ear(head, 36, 8, 1, ear_lift)
    head.poly([(12, 9), (15, 5), (20, 2), (28, 2), (33, 4), (36, 9),
               (36, 16), (37, 20), (35, 24), (31, 26), (29, 24),
               (26, 27), (22, 25), (18, 26), (14, 24), (11, 20)], P['hair_base'], INK)
    head.poly([(12, 16), (16, 21), (20, 22), (21, 19), (25, 22),
               (29, 21), (31, 18), (34, 19), (36, 14), (36, 20),
               (34, 23), (31, 25), (29, 23), (26, 26), (22, 24),
               (18, 25), (14, 23), (12, 20)], P['hair_shade'])
    for wave in ([(14, 15), (16, 8), (20, 5), (23, 4)],
                 [(19, 19), (20, 13), (23, 8), (26, 5)],
                 [(27, 19), (30, 15), (31, 10), (29, 6)]):
        head.line(wave, P['hair_light'], 2)
    head.line([(33, 12), (33, 17), (31, 21)], '#C99A73')
    head.line([(17, 15), (17, 19), (19, 21)], '#C99A73')
    return head.image


def profile_head(ear_lift, visible_clip):
    head = Pixels(FRAME_SIZE)
    head.poly([(12, 10), (15, 6), (21, 2), (28, 2), (34, 5), (37, 10),
               (36, 15), (37, 20), (35, 24), (32, 26), (28, 25),
               (24, 27), (20, 25), (17, 24), (15, 19)], P['hair_shade'], INK)
    head.poly([(13, 12), (18, 10), (24, 10), (29, 14), (27, 21),
               (24, 25), (20, 26), (15, 24), (12, 21), (10, 20),
               (12, 18)], P['skin'], '#9B6853')
    head.poly([(12, 12), (13, 8), (18, 4), (22, 3), (28, 3), (33, 5),
               (34, 9), (31, 14), (27, 16), (24, 18), (22, 15),
               (20, 13), (17, 12), (16, 16), (13, 15)], P['hair_base'], INK)
    head.line([(15, 10), (19, 6), (24, 5), (28, 6)], P['hair_light'], 2)
    head.line([(21, 8), (23, 12), (26, 14)], P['hair_shade'])
    head.line([(33, 17), (34, 21), (32, 24)], P['hair_light'])
    amber_eye(head, 16, 18, 'normal')
    head.line([(16, 22), (19, 22)], P['skin_blush'])
    head.line([(13, 22), (14, 23), (16, 23)], '#9F6050')
    dog_ear(head, 26, 9, 1, ear_lift)
    if visible_clip:
        star_clip(head, 18, 4)
    return head.image


def slippers(sprite, feet):
    for x, y in feet:
        sprite.box(x+1, y-2, x+4, y+1, P['sock'], INK)
        sprite.poly([(x, y+1), (x+4, y+1), (x+5, y+3), (x+4, y+4),
                     (x-1, y+4), (x-1, y+2)], P['slipper'], INK)
        sprite.line([(x, y+3), (x+4, y+3)], P['slipper_shade'])
        sprite.dot(x+1, y+2, '#FFE49C')


def apron_pocket(sprite, x, y, candies):
    for (dx, dy), color in zip(((1, -2), (3, -3), (5, -2)), candies):
        sprite.poly([(x+dx-1, y+dy), (x+dx+1, y+dy-1), (x+dx+2, y+dy+2),
                     (x+dx, y+dy+2)], color)
        sprite.dot(x+dx+1, y+dy, '#FFF8D0')
    sprite.poly([(x, y), (x+7, y), (x+7, y+2), (x+5, y+4),
                 (x+2, y+4), (x, y+2)], P['apron_base'], '#C7A889')
    sprite.line([(x+1, y), (x+6, y)], '#E5CDAF')


def apron_bow(sprite):
    sprite.poly([(22, 33), (21, 36), (17, 39), (22, 38), (24, 35),
                 (27, 38), (31, 38), (28, 35), (26, 32)], P['apron_shade'], '#9F7659')
    sprite.poly([(23, 33), (19, 31), (15, 30), (14, 32), (15, 35),
                 (19, 35), (23, 34), (26, 34), (31, 35), (34, 34),
                 (34, 31), (31, 30), (26, 32)], P['apron_base'], '#8F6248')
    sprite.line([(16, 32), (20, 33), (28, 33), (32, 32)], P['apron_shade'])
    sprite.box(22, 32, 25, 34, P['apron_base'], '#CAA990')


def dress_body(sprite, direction, stride, swing, sitting, *, feet=None):
    side = -1 if direction == 'up' else 1
    dog_tail(sprite, 19 if direction == 'up' else 32, 27, swing, side)
    if feet is None:
        if sitting:
            feet = [(14, 36), (30, 36)]
        elif direction == 'left':
            feet = [(20+stride, 37 if stride <= 0 else 35), (24-stride, 36 if stride >= 0 else 35)]
        else:
            feet = [(18, 37 + min(0, stride)), (26, 37 - max(0, stride))]
    slippers(sprite, feet)
    sprite.poly([(18, 26), (22, 24), (27, 24), (32, 26), (34, 30),
                 (32, 34), (16, 34), (14, 31), (15, 28)], P['shirt_base'], INK)
    sprite.line([(15, 30), (17, 32), (19, 32)], P['shirt_shade'])
    sprite.line([(29, 32), (32, 32), (33, 30)], P['shirt_shade'])
    hem = 40 if sitting else 39
    sprite.poly([(19, 26), (21, 27), (22, 29), (27, 29), (29, 26),
                 (31, 27), (31, 31), (34, hem-2), (31, hem), (17, hem),
                 (14, hem-2), (18, 31)], P['dress_base'], INK)
    for x, end in ((20, 18), (23, 23), (28, 29)):
        sprite.line([(x, 32), (end, hem-1)], P['dress_shade'])
    sprite.line([(17, hem-2), (31, hem-2)], '#C48554')
    if direction == 'up':
        apron_bow(sprite)
    elif direction == 'left':
        sprite.poly([(18, 30), (26, 31), (26, 37), (23, 38), (15, 37),
                     (17, 34)], P['apron_base'], '#BE987A')
        apron_pocket(sprite, 16, 33, (P['candy_pink'], P['candy_blue'], P['candy_yellow']))
        sprite.poly([(29, 31), (33, 30), (34, 33), (31, 34)], P['apron_base'], '#99725A')
    else:
        sprite.poly([(19, 31), (29, 31), (32, 35), (31, 38), (17, 38),
                     (16, 36)], P['apron_base'], '#BD9574')
        sprite.line([(20, 31), (28, 31)], P['apron_shade'])
        apron_pocket(sprite, 16, 33, (P['candy_yellow'], P['candy_pink'], P['candy_blue']))
        apron_pocket(sprite, 25, 33, (P['candy_blue'], P['candy_yellow'], P['candy_pink']))
        for x in (20, 28):
            sprite.dot(x, 28, P['dress_shade'])
            sprite.dot(x, 29, '#D49E63')


def reflect_character(image):
    reflected = Pixels(FRAME_SIZE)
    reflected.paste(image.transpose(Image.Transpose.FLIP_LEFT_RIGHT), 1, 0)
    return reflected.image


def standing(direction, frame, walking=False):
    sprite = Pixels(FRAME_SIZE)
    side_view = direction in ('left', 'right')
    stride = (-2, 0, 2, 0)[frame] if walking else 0
    swing = (-2, 0, 2, -1)[frame]
    dress_body(sprite, 'left' if side_view else direction, stride, swing, False)
    if direction == 'up':
        head = back_head(swing // 2)
    elif side_view:
        head = profile_head(swing // 2, visible_clip=direction == 'left')
    else:
        head = front_head('blink' if not walking and frame == 2 else 'normal', swing // 2)
    sprite.paste(head, 0, -1 if frame == 1 else 0)
    if direction == 'right':
        return reflect_character(sprite.image)
    return sprite.image


def sleeping(frame):
    sprite = Pixels(FRAME_SIZE)
    rise = (0, -1, -2, -1)[frame]
    sprite.oval(3, 35, 45, 41, (89, 50, 33, 64))
    sprite.poly([(6, 21), (20, 19), (25, 23), (25, 35), (20, 39),
                 (6, 38), (3, 33), (3, 25)], '#FFF4E0', '#A8785C')
    sprite.line([(5, 26), (5, 32), (8, 36)], '#E6CCB4')
    sprite.poly([(6, 24), (11, 20), (18, 19), (24, 22), (26, 29), (24, 34),
                 (19, 37), (12, 36), (8, 33)], P['hair_base'], INK)
    sprite.oval(10, 24, 25, 35, P['skin'], '#AD765D')
    sprite.poly([(7, 25), (11, 22), (17, 21), (21, 22), (23, 26),
                 (20, 28), (18, 25), (16, 27), (11, 28), (11, 31), (8, 31)],
                P['hair_base'], '#A47356')
    sprite.line([(10, 25), (13, 23), (16, 23)], P['hair_light'])
    sprite.oval(5, 26, 11, 35, P['ear_root'], INK)
    sprite.oval(6, 30, 10, 34, P['ear_tip'])
    amber_eye(sprite, 15, 30, 'blink')
    amber_eye(sprite, 22, 29, 'blink')
    sprite.dot(19, 33, '#A56655')
    if frame == 3:
        sprite.dot(19, 34, '#DBA38A')
    sprite.line([(12, 33), (14, 33)], P['skin_blush'])
    star_clip(sprite, 18, 16)
    sprite.poly([(23, 28+rise), (28, 26+rise), (38, 27+rise), (44, 31),
                 (45, 37), (41, 40), (23, 40), (20, 38), (21, 33)], '#F3CC81', '#A76D42')
    sprite.poly([(24, 29+rise), (28, 27+rise), (37, 28+rise), (42, 32),
                 (43, 36), (36, 37), (22, 36)], '#FFE1A0')
    sprite.line([(22, 30+rise), (25, 28+rise), (33, 27+rise), (38, 29+rise)], '#FFF1C3', 2)
    pixel_star(sprite, 28, 33+rise//2, '#FFF6D1')
    pixel_star(sprite, 37, 34, '#FFF6D1')
    sprite.dot(40, 38, '#FFEAB4')
    sprite.dot(32, 38, '#FFEAB4')
    return sprite.image


def held_plate(sprite, y, tea):
    sprite.oval(14, y+2, 34, y+8, '#F8EBDC', '#916452')
    sprite.oval(16, y+2, 32, y+6, WHITE, '#DFC0A9')
    if tea:
        sprite.oval(27, y-3, 32, y+2, WHITE, '#A97657')
        sprite.poly([(20, y-4), (29, y-4), (28, y+2), (26, y+4),
                     (22, y+3)], '#F9E2C9', '#96654D')
        sprite.oval(20, y-5, 29, y-3, '#A16A4B', '#80563F')
        sprite.dot(23, y-4, '#FFF0D7')
        sprite.line([(26, y-6), (25, y-7), (26, y-8)], '#FFFBF2')
    else:
        pixel_star(sprite, 24, y+1, P['slipper'], '#B47F50')
        sprite.dot(24, y, CREAM)
        sprite.dot(26, y+1, '#E4A36A')
    sprite.oval(13, y+3, 18, y+7, P['skin'], '#9A6850')
    sprite.oval(30, y+3, 35, y+7, P['skin'], '#9A6850')


def open_book(sprite, y, writing=False):
    cover = '#B87970' if writing else '#6C9294'
    sprite.poly([(12, y+1), (20, y), (24, y+2), (29, y), (36, y+1),
                 (35, y+9), (29, y+9), (24, y+10), (20, y+9), (13, y+9)], cover, '#6F574C')
    sprite.poly([(13, y+1), (19, y), (24, y+2), (29, y), (35, y+1),
                 (34, y+7), (29, y+7), (24, y+9), (20, y+7), (14, y+7)], '#FFF1D4')
    sprite.line([(24, y+2), (24, y+8)], '#BE9980')
    sprite.line([(16, y+2), (20, y+2), (22, y+3)], '#D9BFA0')
    sprite.line([(16, y+4), (20, y+4), (22, y+5)], '#D9BFA0')
    for offset in (2, 4):
        sprite.line([(27, y+offset+1), (30, y+offset), (33, y+offset)], '#D9BFA0')
    sprite.oval(11, y+3, 15, y+7, P['skin'], '#9D6B57')
    if not writing:
        sprite.oval(33, y+3, 37, y+7, P['skin'], '#9D6B57')


def life_action(pose, frame):
    sprite = Pixels(FRAME_SIZE)
    swing = (-2, 0, 2, -1)[frame]
    tray = pose in ('drinking_tea', 'eating_snack')
    story = pose == 'reading'
    face = ('smile' if tray and frame else 'normal')
    if pose == 'lurking_phone':
        face = 'smug'
    dress_body(sprite, 'down', 0, swing, sitting=not tray)
    sprite.paste(front_head(face, swing // 2, headphones=story), 0, frame % 2 - 1)
    if tray:
        held_plate(sprite, 28 if frame else 30, tea=pose == 'drinking_tea')
    elif story:
        open_book(sprite, 29 + frame % 2)
    elif pose == 'typing_chat':
        sprite.poly([(14, 30), (34, 30), (37, 38), (11, 38)], '#B4A8A1', '#735D56')
        sprite.box(16, 30, 32, 33, '#D0BEC0', '#886B64')
        sprite.box(18, 30, 30, 32, '#87A4A9')
        sprite.line([(18, 31), (23, 31)], BLUE)
        sprite.line([(27, 32), (30, 32)], PINK)
        sprite.box(15, 34, 33, 36, '#7A6F6C')
        for x in range(16, 33, 2):
            sprite.dot(x, 34, '#DCC7BC')
            sprite.dot(x, 36, '#DCC7BC')
        sprite.oval(15+frame, 30-frame, 20+frame, 34-frame, P['skin'], '#9D6B57')
        sprite.oval(28-frame, 29+frame, 33-frame, 33+frame, P['skin'], '#9D6B57')
    elif pose == 'writing_note':
        open_book(sprite, 29, writing=True)
        sprite.line([(32-frame, 28), (27+frame, 34)], '#925D49', 2)
        sprite.dot(27+frame, 34, INK)
        sprite.oval(30-frame, 29, 35-frame, 33, P['skin'], '#9D6B57')
    elif pose == 'leave_note':
        open_book(sprite, 29, writing=True)
        sprite.poly([(25, 28), (37, 27), (38, 37), (26, 38)], '#FFF0B8', '#B7844C')
        sprite.line([(27, 31), (35, 30)], '#C99C5E')
        sprite.line([(27, 33), (33, 33)], '#C99C5E')
        sprite.oval(29-frame, 27, 34-frame, 31, P['skin'], '#9D6B57')
        sprite.line([(37, 29), (31+frame, 36)], '#925D49', 2)
        sprite.dot(31+frame, 36, INK)
    elif pose == 'lurking_phone':
        x, y = 20, 28-frame
        sprite.poly([(x, y), (x+8, y-1), (x+9, y+1), (x+8, y+10),
                     (x+1, y+10)], '#815B59', INK)
        sprite.box(x+1, y+1, x+7, y+7, '#91AEAF')
        sprite.box(x+2, y+2, x+4, y+3, CREAM)
        sprite.box(x+4, y+4, x+6, y+5, '#EFC7BC')
        sprite.line([(x+3, y+8), (x+5, y+8)], PINK)
        sprite.oval(17, y+3, 22, y+7, P['skin'], '#9D6B57')
        sprite.oval(27, y+5, 32, y+9, P['skin'], '#9D6B57')
    else:
        sprite.poly([(11, 29), (28, 30), (28, 40), (12, 39)], '#D7A276', '#885C46')
        sprite.poly([(13, 30), (26, 31), (26, 38), (13, 37)], '#FFF1D9')
        sprite.line([(15, 36), (19, 33), (22, 36), (25, 34)], LEAF)
        sprite.dot(18, 32, GOLD)
        sprite.oval(10, 33, 15, 37, P['skin'], '#9D6B57')
        sprite.line([(33, 27+frame), (22+frame, 35)], '#9C5E4A', 2)
        sprite.dot(22+frame, 35, PINK)
        sprite.oval(28, 29+frame, 33, 33+frame, P['skin'], '#9D6B57')
    return sprite.image


def reaction(expression):
    sprite = Pixels(FRAME_SIZE)
    body = Pixels(FRAME_SIZE)
    dress_body(body, 'down', 0, -2 if expression == 'star' else 1, sitting=expression == 'smug')
    ear = -3 if expression == 'confused' else 1
    head = front_head(expression, ear)
    if expression == 'star':
        body.paste(head, 0, 0)
        held_plate(body, 28, tea=False)
        sprite.paste(body.image, 0, -2)
        pixel_star(sprite, 5, 7, GOLD, '#C58552')
        pixel_star(sprite, 43, 9, PINK, '#C58552')
    elif expression == 'pout':
        body.paste(head, 0, 0)
        body.oval(14, 25, 19, 29, P['skin'], '#9D6B57')
        body.oval(29, 25, 34, 29, P['skin'], '#9D6B57')
        sprite.paste(body.image, 0, 0)
    elif expression == 'smug':
        body.poly([(14, 36), (17, 33), (20, 34), (22, 38), (20, 40),
                   (15, 40)], '#BC8051', P['dress_shade'])
        body.poly([(27, 37), (29, 33), (32, 33), (35, 36), (33, 40),
                   (28, 40)], '#BC8051', P['dress_shade'])
        body.paste(head, 0, 4)
        body.poly([(44, 23), (47, 19), (47, 36), (44, 36), (42, 31),
                   (37, 29), (43, 27)], '#C9ADA1', '#886C61')
        body.line([(44, 29), (46, 32)], '#AC8C7E')
        body.poly([(32, 32), (35, 29), (37, 27), (39, 30), (35, 34)], P['shirt_base'], INK)
        body.oval(36, 26, 40, 30, P['skin'], '#9D6B57')
        body.oval(17, 27, 22, 32, P['skin'], '#9D6B57')
        sprite.paste(body.image, 0, 0)
    else:
        body.paste(head, -2, 1)
        body.oval(29, 25, 34, 30, P['skin'], '#9D6B57')
        sprite.paste(body.image, 0, 0)
    return sprite.image


def gesture_arm(sprite, shoulder, elbow, wrist):
    points = [shoulder, elbow, wrist]
    sprite.line(points, INK, 6)
    sprite.line(points, P['shirt_base'], 4)
    sprite.line([elbow, wrist], P['shirt_shade'])
    x, y = wrist
    sprite.oval(x-2, y-2, x+2, y+2, P['skin'], '#9D6B57')
    sprite.dot(x, y-1, P['hair_light'])


def beat_note(sprite, x, y, color):
    sprite.oval(x-2, y+4, x+1, y+6, color, '#926D59')
    sprite.line([(x+1, y+5), (x+1, y), (x+3, y+1), (x+4, y+3)], '#926D59')
    sprite.dot(x+2, y+1, color)


def music_frame(stage):
    sprite = Pixels(FRAME_SIZE)
    lean = (0, -2, 0, 2)[stage]
    dress_body(sprite, 'down', 0, (0, -2, 1, 2)[stage], sitting=True)
    sprite.paste(front_head('smile' if stage in (1, 2) else 'normal', lean//2, headphones=True),
                 lean, (2, 1, 2, 3)[stage])
    if stage in (1, 2):
        gesture_arm(sprite, (16, 28), (12, 27), (10+lean, 20+stage))
    else:
        sprite.oval(13, 30+stage//2, 18, 34+stage//2, P['skin'], '#9D6B57')
    sprite.oval(29, 31, 34, 35, P['skin'], '#9D6B57')
    x, y, shade = ((42, 6, GOLD), (5, 6, PINK), (42, 3, BLUE), (6, 9, GOLD))[stage]
    beat_note(sprite, x, y, shade)
    return sprite.image


def stretch_frame(stage):
    sprite = Pixels(FRAME_SIZE)
    dress_body(sprite, 'down', 0, (0, -2, 1, 2)[stage], sitting=False)
    sprite.paste(front_head(('normal', 'blink', 'blink', 'smile')[stage], (0, 2, 1, -1)[stage]),
                 0, (0, -1, -1, 1)[stage])
    left, right = ((29, 29), (9, 8), (6, 10), (23, 25))[stage]
    gesture_arm(sprite, (16, 28), (10, 25 if stage in (0, 3) else 18), (7, left))
    gesture_arm(sprite, (32, 28), (38, 25 if stage in (0, 3) else 18), (41, right))
    if stage in (1, 2):
        sprite.oval(22, 21, 26, 25, '#A96856')
        sprite.dot(24, 24, PINK)
    return sprite.image


def happy_frame(stage):
    sprite = Pixels(FRAME_SIZE)
    dress_body(sprite, 'down', 0, (-2, 2)[stage], sitting=False)
    sprite.paste(front_head(('star', 'smile')[stage], (-1, 2)[stage]), 0, -stage)
    gesture_arm(sprite, (16, 28), (11, 29), (9, 25-stage*5))
    gesture_arm(sprite, (31, 28), (36, 29), (39, 24-stage*4))
    pixel_star(sprite, 43, 6+stage*2, GOLD, '#CB904E')
    sprite.dot(5, 13-stage*3, PINK)
    return sprite.image


def shy_frame(stage):
    sprite = Pixels(FRAME_SIZE)
    dress_body(sprite, 'down', 0, (0, -2)[stage], sitting=False)
    sprite.paste(front_head('pout' if stage == 0 else 'blink', stage*2), -stage, stage)
    if stage:
        for x in (14, 30):
            sprite.oval(x, 21, x+4, 24, P['skin_blush'])
            sprite.line([(x+1, 23), (x+2, 24)], '#ED968A')
    gesture_arm(sprite, (16, 30), (16, 28), (18, 27-stage))
    gesture_arm(sprite, (31, 30), (31, 29), (29, 28-stage))
    return sprite.image


def smug_frame(stage):
    sprite = Pixels(FRAME_SIZE)
    dress_body(sprite, 'down', 0, (1, -2)[stage], sitting=True)
    sprite.paste(front_head('smug', (1, -1)[stage]), stage, 2+stage)
    gesture_arm(sprite, (18, 29), (18, 31), (21, 27))
    gesture_arm(sprite, (31, 30), (34, 31), (37, 28-stage*3))
    if stage:
        sprite.line([(23, 26), (24, 27), (26, 27), (28, 25)], '#9D6150')
        pixel_star(sprite, 42, 10, '#E7BFE4', '#996E9A')
    return sprite.image


def confused_frame(stage):
    sprite = Pixels(FRAME_SIZE)
    dress_body(sprite, 'down', 0, (0, 2)[stage], sitting=False)
    sprite.paste(front_head('confused', (-3, 0)[stage]), -2+stage*3, 1-stage)
    gesture_arm(sprite, (31, 29), (35, 28), (33+stage, 24))
    x, y = 41+stage, 5-stage
    sprite.line([(x-2, y+2), (x-1, y), (x+1, y), (x+2, y+2),
                 (x, y+4), (x, y+5)], '#977399')
    sprite.dot(x, y+7, '#977399')
    return sprite.image


def craving_frame(stage):
    sprite = Pixels(FRAME_SIZE)
    dress_body(sprite, 'down', 0, (-2, 2)[stage], sitting=False)
    sprite.paste(front_head('star', (-1, 2)[stage]), 0, -stage)
    gesture_arm(sprite, (16, 29), (17, 31), (21, 27-stage))
    gesture_arm(sprite, (32, 29), (31, 31), (27, 27-stage))
    pixel_star(sprite, 42, 10-2*stage, '#FFE1A0', '#A97450')
    sprite.dot(42, 10-2*stage, WHITE)
    sprite.dot(43, 9-2*stage, '#E8AD5F')
    return sprite.image


def reply_frame(stage):
    sprite = Pixels(FRAME_SIZE)
    dress_body(sprite, 'down', 0, (0, 2)[stage], sitting=True)
    sprite.paste(front_head(('normal', 'smile')[stage], (-1, 1)[stage]), 0, 3-stage)
    y = 30 - stage
    sprite.poly([(16, y+1), (29, y), (33, y+2), (32, y+9), (17, y+10)], '#FFF1C9', '#AC805A')
    sprite.poly([(29, y), (29, y+3), (33, y+2)], '#E6B87A', '#C69866')
    sprite.line([(20, y+3), (27, y+3)], '#C7A480')
    sprite.line([(20, y+5), (25, y+5)], '#C7A480')
    sprite.oval(26, y+5, 29, y+8, PINK, '#BE8380')
    sprite.oval(14, y+4, 18, y+7, P['skin'], '#9D6B57')
    sprite.oval(31, y+4, 35, y+7, P['skin'], '#9D6B57')
    return sprite.image


def pondering_frame(stage):
    sprite = Pixels(FRAME_SIZE)
    dress_body(sprite, 'down', 0, (-1, 1)[stage], sitting=False)
    sprite.paste(front_head('confused' if stage else 'normal', (1, -1)[stage]), (0, -2)[stage], stage)
    gesture_arm(sprite, (30, 28), (32, 31), (27-stage, 27))
    y = 5 - stage*2
    sprite.oval(37, y, 46, y+7, '#F9EDD9', '#A4857D')
    for x in (39, 41, 43):
        sprite.dot(x, y+3, '#957687')
    sprite.dot(38, y+8, '#A4857D')
    return sprite.image


def sitting_frame(stage):
    body = Pixels(FRAME_SIZE)
    dress_body(body, 'down', 0, (1, -1)[stage], sitting=True)
    sprite = Pixels(FRAME_SIZE)
    sprite.paste(body.image, 0, -1)
    sprite.paste(front_head(('normal', 'smile')[stage], (0, -1)[stage]), 0, 3+stage)
    slippers(sprite, [(14, 36), (30, 37-stage)])
    sprite.oval(16, 29, 32, 39, '#E3BFBC', '#99766C')
    sprite.line([(18, 32), (21, 31), (28, 31)], '#FADED2')
    pixel_star(sprite, 24, 34, CREAM)
    sprite.oval(14, 32, 19, 36, P['skin'], '#9D6B57')
    sprite.oval(29, 31+stage, 34, 35+stage, P['skin'], '#9D6B57')
    return sprite.image


def chime_frame(stage):
    body = Pixels(FRAME_SIZE)
    dress_body(body, 'down', 0, (-1, 1)[stage], sitting=False)
    sprite = Pixels(FRAME_SIZE)
    sprite.paste(body.image, 0, -2*stage)
    if stage:
        sprite.line([(19, 39), (18, 41), (21, 41)], '#A37752')
        sprite.line([(27, 39), (26, 41), (29, 41)], '#A37752')
    sprite.paste(front_head(('normal', 'smile')[stage], (0, -2)[stage]), -2, -stage)
    gesture_arm(sprite, (15, 27), (11, 28), (9, 31-stage))
    gesture_arm(sprite, (30, 26-stage), (36, 21-2*stage), (39, 16-3*stage))
    x = 43 + stage
    sprite.line([(42, 2), (42, 5), (x, 7)], '#9C7354')
    sprite.poly([(x-2, 9), (x-1, 6), (x+1, 6), (x+2, 9), (x+2, 10),
                 (x-2, 10)], '#F1CD8B', '#9D774E')
    sprite.dot(x, 11, GOLD)
    if stage:
        sprite.dot(38, 7, GOLD)
    return sprite.image


def tree_frame(stage):
    sprite = Pixels(FRAME_SIZE)
    dress_body(sprite, 'left', 0, (-2, 2)[stage], sitting=False)
    sprite.paste(profile_head((-1, 2)[stage], visible_clip=True), 1+stage, 0)
    branch_y = 25 - stage*3
    sprite.line([(2, branch_y+5), (8, branch_y+4), (14, branch_y)], '#99754F', 2)
    sprite.oval(2, branch_y-2, 8, branch_y+3, LEAF_HIGH, LEAF)
    sprite.oval(8, branch_y-4, 13, branch_y+1, '#A4B875', LEAF)
    sprite.dot(8, branch_y-1, GOLD)
    sprite.dot(6, 13+stage*4, '#F7D186')
    sprite.dot(4, 14+stage*4, GOLD)
    sprite.dot(9, 11+stage*5, '#F2B96E')
    gesture_arm(sprite, (18, 27), (15, 28), (12, branch_y+3))
    gesture_arm(sprite, (24, 28), (20, 32), (14, branch_y+6))
    return sprite.image


V5_ANIMATIONS = (
    ('listening_music', 21, (0, 1, 2, 3), 5, music_frame),
    ('idle_stretch', 22, (0, 1, 2, 3), 4, stretch_frame),
    ('react_happy', 23, (0, 1), 4, happy_frame),
    ('react_shy', 23, (2, 3), 4, shy_frame),
    ('react_smug', 24, (0, 1), 4, smug_frame),
    ('react_confused', 24, (2, 3), 4, confused_frame),
    ('craving_snack', 25, (0, 1), 4, craving_frame),
    ('reading_reply', 25, (2, 3), 3, reply_frame),
    ('pondering', 26, (0, 1), 3, pondering_frame),
    ('sitting_rest', 26, (2, 3), 3, sitting_frame),
    ('ringing_chime', 27, (0, 1), 5, chime_frame),
    ('shaking_tree', 27, (2, 3), 5, tree_frame),
)


def running_frame(direction, stage):
    runner = Pixels(FRAME_SIZE)
    stride = (-4, -1, 4, 1)[stage]
    bob = int(stage in (1, 3))
    swing = (-2, 1, 2, -1)[stage]
    side = direction in ('left', 'right')
    if side:
        feet = [(17+stride, 37-bob), (26-stride, 37-2*bob)]
        dress_body(runner, 'left', 0, swing, sitting=False, feet=feet)
        runner.paste(profile_head(swing//2, visible_clip=direction == 'left'), -2, -bob)
        gesture_arm(runner, (21, 28), (17, 32), (15+stride, 31-bob))
    else:
        feet = [(16+bob, 37-int(stride > 0)*3), (28-bob, 37-int(stride < 0)*3)]
        dress_body(runner, direction, 0, swing, sitting=False, feet=feet)
        head = back_head(swing//2) if direction == 'up' else front_head('normal', swing//2)
        runner.paste(head, (-1, 0, 1, 0)[stage], -bob)
        gesture_arm(runner, (16, 28), (13, 30), (12, 31+stride//2))
        gesture_arm(runner, (32, 28), (35, 30), (36, 31-stride//2))
    if stage in (0, 2):
        x = 40 if side else 7 if stage == 0 else 40
        runner.line([(x, 38), (x+3, 38)], '#D4A779')
        runner.dot(x+1, 40, '#E5BD8C')
    return reflect_character(runner.image) if direction == 'right' else runner.image


RUN_DIRECTIONS = ('down', 'up', 'left', 'right')


def build_character():
    first_run_row = max(row for _, row, _, _, _ in V5_ANIMATIONS) + 1
    row_count = first_run_row + len(RUN_DIRECTIONS)
    sheet = Pixels((192, row_count * FRAME_SIZE[1]))
    poses = {}

    def put(row, columns, frames):
        for col, frame in zip(columns, frames):
            sheet.paste(frame, col * FRAME_SIZE[0], row * FRAME_SIZE[1])

    def pose(name, row, columns, fps=FPS):
        poses[name] = {'row': row, 'cols': list(columns), 'fps': fps if len(columns) > 1 else 0}

    columns = range(4)
    for row, direction in enumerate(('down', 'up', 'left', 'right')):
        for offset, prefix in ((0, 'idle'), (4, 'walk')):
            put(row+offset, columns, (standing(direction, col, walking=bool(offset)) for col in columns))
            pose(f'{prefix}_{direction}', row+offset, columns)
    put(8, columns, (sleeping(col) for col in columns))
    pose('sleeping', 8, columns)
    put(10, columns, (life_action('reading', col) for col in columns))
    pose('reading', 10, columns)

    # Four cells per row with explicit two-frame ranges for paired actions.
    for row, names in ((9, ('drinking_tea', 'eating_snack')),
                       (11, ('typing_chat',)),
                       (12, ('lurking_phone', 'drawing_meme'))):
        for index, name in enumerate(names):
            frames = (index * 2, index * 2 + 1)
            put(row, frames, (life_action(name, stage) for stage in range(2)))
            pose(name, row, frames)

    # Preserve the V4 atlas prefix for clients that still use fixed coordinates.
    put(13, columns, (reaction(face) for face in ('star', 'pout', 'smug', 'confused')))

    # Row 14: writing and leaving a note, two frames each.
    put(14, (0, 1), (life_action('writing_note', stage) for stage in range(2)))
    pose('writing_note', 14, (0, 1))
    put(14, (2, 3), (life_action('leave_note', stage) for stage in range(2)))
    pose('leave_note', 14, (2, 3))

    put(15, columns, (standing('down', 0), reaction('star'),
                      life_action('reading', 0), reaction('confused')))

    for name, row, cols, fps in (
        ('browsing_books', 16, (0, 1, 2, 3), 5),
        ('baking', 17, (0, 1, 2, 3), 6),
        ('stargazing', 18, (0, 1, 2, 3), 3),
        ('sunning_quilt', 19, (0, 1), 5),
        ('watering_plants', 19, (2, 3), 5),
        ('petting_cat', 20, (0, 1), 6),
        ('gazebo_tea', 20, (2, 3), 5),
    ):
        put(row, cols, (home_action(name, stage) for stage in range(len(cols))))
        pose(name, row, cols, fps)
    for name, row, cols, fps, draw_frame in V5_ANIMATIONS:
        put(row, cols, (draw_frame(stage) for stage in range(len(cols))))
        pose(name, row, cols, fps)
    for row, direction in enumerate(RUN_DIRECTIONS, first_run_row):
        put(row, columns, (running_frame(direction, stage) for stage in columns))
        pose(f'run_{direction}', row, columns, 10)
    return sheet.image, poses


def home_action(name, stage):
    sprite = Pixels(FRAME_SIZE)
    swing = (-2, 0, 2, -1)[stage]
    if name == 'stargazing':
        sprite.oval(3, 33, 44, 41, (106, 70, 63, 60))
        sprite.poly([(6, 28), (17, 25), (37, 28), (43, 35), (40, 40),
                     (10, 40), (4, 36)], '#BDB1C7', '#765D76')
        sprite.line([(8, 36), (18, 38), (37, 37)], '#E5D8DB', 2)
        slippers(sprite, [(33, 32), (38, 31)])
        sprite.poly([(16, 28), (23, 26), (31, 29), (34, 32), (30, 37),
                     (18, 38)], P['dress_base'], INK)
        apron_pocket(sprite, 25, 31, (PINK, BLUE, GOLD))
        sprite.paste(front_head('star' if stage != 2 else 'blink', swing // 2), -6, 12)
        sprite.oval(25, 32, 29, 35, P['skin'], '#A3725B')
        pixel_star(sprite, 40, 17+stage%2, GOLD)
        sprite.dot(34, 12+stage, '#F5D6B0')
        return sprite.image

    crouch = name in ('petting_cat', 'gazebo_tea')
    dress_body(sprite, 'down', 0, swing, crouch)
    face = 'smile' if name in ('gazebo_tea', 'petting_cat') or name == 'baking' and stage == 3 else 'normal'
    sprite.paste(front_head(face, swing // 2), 0, 3 if crouch else -int(stage == 1))
    if name == 'browsing_books':
        open_book(sprite, 26)
        sprite.line([(13, 34), (22, 35), (24, 37), (34, 35)], '#9C684A', 2)
        sprite.line([(15, 35), (21, 36)], '#DFB182')
        if stage in (1, 2):
            sprite.poly([(24, 29), (26+2*stage, 24+stage), (33, 29), (25, 33)], '#FFF9E8', '#CDA985')
    elif name == 'baking':
        for x, y in ((13, 29-stage%2), (29, 30-(stage+1)%2)):
            sprite.poly([(x, y+4), (x+1, y+1), (x+3, y+1), (x+4, y),
                         (x+6, y+1), (x+6, y+5), (x+4, y+7), (x+1, y+7)], '#DE8791', '#874C52')
            sprite.line([(x+2, y+4), (x+3, y+2), (x+5, y+2)], '#FFD3C5')
            sprite.line([(x+2, y+6), (x+4, y+6)], '#F7BD9E')
        if stage in (1, 3):
            pixel_star(sprite, 43, 18-stage, GOLD, '#CA9349')
    elif name == 'sunning_quilt':
        top = 29 - stage
        sprite.poly([(9, top+1), (17, top-1), (32, top-1), (38, top+1),
                     (37, 40), (33, 39), (27, 41), (10, 40)], '#F5CB7D', '#A87549')
        sprite.line([(11, top+2), (18, top+1), (30, top+1), (36, top+3)], '#FFF4C9', 2)
        pixel_star(sprite, 17, 35, CREAM)
        pixel_star(sprite, 30, 35+stage, CREAM)
        sprite.oval(8+stage, top-1, 13+stage, top+3, P['skin'], '#9D6B57')
        sprite.oval(32, top-1+stage, 37, top+3+stage, P['skin'], '#9D6B57')
    elif name == 'watering_plants':
        sprite.oval(20, 27, 31, 35, '#A4DCDB', '#477C79')
        sprite.oval(22, 29, 28, 33, '#00000000')
        sprite.poly([(21, 32), (33, 32), (36, 39), (33, 41), (23, 41)], '#86B8B3', '#477C79')
        sprite.line([(25, 34), (31, 34), (33, 36)], '#D9EBDB')
        spout = 30 + stage * 4
        sprite.poly([(31, 35), (36, 34), (41, spout), (44, spout+2), (37, 38),
                     (33, 39)], '#9ACFC7', '#477C79')
        sprite.oval(24, 29-stage, 29, 33-stage, P['skin'], '#9D6B57')
        for x, y in ((45, spout+3), (46, spout+5), (43, spout+6)):
            sprite.dot(x, y, BLUE)
    elif name == 'petting_cat':
        sprite.poly([(30, 29), (34, 29), (41, 34-stage), (42, 37-stage),
                     (38, 38-stage), (32, 35)], P['shirt_base'], INK)
        sprite.oval(39, 34-stage, 45, 38-stage, P['skin'], '#9D6B57')
        sprite.line([(16, 25), (18, 25)], P['skin_blush'])
        sprite.line([(30, 25), (32, 25)], P['skin_blush'])
    else:
        held_plate(sprite, 31 - stage, tea=True)
    return sprite.image


CAT_COAT = '#D48F58'
CAT_BELLY = '#FFF0D5'
CAT_STRIPE = '#9C5F3D'


def cat_pose(name, frame):
    cat = Pixels((16, 16))
    cat.oval(1, 11, 14, 13, (68, 51, 40, 75))
    if name == 'rolling':
        cat.oval(2+frame%2, 6, 13+frame%2, 12, CAT_COAT, INK)
        cat.oval(5, 7, 11, 11, CAT_BELLY)
        for x in (7, 11):
            cat.oval(x, 4+frame%2, x+2, 7+frame%2, CAT_BELLY, CAT_STRIPE)
        cat.poly([(2, 8), (1, 11), (2, 13), (5, 12), (6, 10), (5, 7)], CAT_COAT, INK)
        cat.dot(3, 10, INK)
        cat.dot(4, 11, PINK)
        cat.line([(12, 9), (14, 8-frame%2), (14, 5+frame//2)], CAT_STRIPE, 2)
        return cat.image
    if name == 'sleeping':
        cat.oval(2, 7-frame, 14, 12, CAT_COAT, INK)
        cat.line([(4, 9), (7, 8), (10, 8), (12, 10), (10, 11)], CAT_STRIPE)
        cat.poly([(2, 9), (1, 6), (4, 7), (6, 6), (8, 9),
                  (7, 12), (3, 12)], CAT_BELLY, INK)
        cat.line([(3, 10), (5, 10)], CAT_STRIPE)
        cat.dot(6, 11, PINK)
        cat.dot(10+frame, 4-frame, '#B4AEC8')
        return cat.image

    lift = int(frame in (1, 3)) if name == 'walk' else 0
    cat.line([(11, 9), (13, 7), (14, 4+lift), (13, 3+lift)], INK, 3)
    cat.line([(11, 9), (13, 7), (14, 4+lift), (13, 3+lift)], CAT_COAT)
    for x, offset in ((5, frame%2), (10, (frame//2)%2)):
        cat.box(x, 10, x+2, 12-offset if name == 'walk' else 12, CAT_COAT, INK)
    cat.oval(4, 6-lift, 12, 11-lift, CAT_COAT, INK)
    cat.line([(9, 7-lift), (8, 9-lift)], CAT_STRIPE)
    cat.dot(11, 8-lift, CAT_STRIPE)
    head_y = 2 - (frame%2 if name == 'happy' else lift)
    cat.poly([(1, head_y+3), (1, head_y), (3, head_y+2), (5, head_y+2),
              (7, head_y), (8, head_y+4), (8, head_y+7), (6, head_y+9),
              (3, head_y+9), (1, head_y+7)], CAT_COAT, INK)
    cat.dot(2, head_y+2, PINK)
    cat.dot(6, head_y+2, PINK)
    cat.oval(2, head_y+5, 7, head_y+8, CAT_BELLY)
    cat.line([(7, head_y+8), (8, head_y+7)], '#6E9F9D')
    cat.dot(7, head_y+8, GOLD)
    cat.dot(3, head_y+5, INK)
    cat.dot(6, head_y+5, INK)
    cat.dot(4, head_y+7, '#B86C68')
    if name == 'idle' and frame in (1, 2):
        cat.oval(2+frame%2, 9, 5+frame%2, 11, CAT_BELLY, CAT_STRIPE)
        cat.dot(4, 9, PINK)
    elif name == 'happy':
        cat.line([(2, head_y+5), (3, head_y+4), (4, head_y+5)], '#9C5F3D')
        cat.dot(11, 1+frame, PINK)
        cat.dot(12, 2+frame, GOLD)
    elif name == 'idle' and frame == 3:
        cat.dot(3, head_y+5, CAT_STRIPE)
        cat.dot(6, head_y+5, CAT_STRIPE)
    return cat.image


def build_cat_sheet():
    sheet = Pixels((128, 160))
    specs = (
        ('idle', 0, range(4), 5), ('walk_left', 1, range(4), 6),
        ('walk_right', 2, range(4), 6), ('rolling', 3, range(4), 6),
        ('sleeping', 4, (0, 1), 2), ('happy', 4, (2, 3), 6),
    )
    poses = {}
    for name, row, cols, fps in specs:
        poses[name] = {'row': row, 'cols': list(cols), 'fps': fps}
        for stage, col in enumerate(cols):
            frame = cat_pose('walk' if name.startswith('walk_') else name, stage)
            if name == 'walk_right':
                frame = frame.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            sheet.paste(scaled(frame), col * TILE_SIZE, row * TILE_SIZE)
    return sheet.image, poses


def status_icons():
    sleep, note, love, steam, chat, star, doubt, smug = [Pixels((24, 24)) for _ in range(8)]
    for x, y, length, color in ((3, 13, 6, '#8293A5'), (10, 8, 5, '#9AA5B8'),
                                 (16, 4, 4, '#A6AAC5')):
        path = [(x, y), (x+length, y), (x, y+length), (x+length, y+length)]
        sleep.line([(a+1, b+1) for a, b in path], '#535972', 2)
        sleep.line(path, color, 2)
    note.oval(3, 14, 10, 19, '#E8A44C', WOOD_DARK)
    note.oval(12, 12, 19, 17, '#E8A44C', WOOD_DARK)
    note.line([(9, 16), (9, 6), (18, 4), (18, 14)], WOOD_DARK, 2)
    note.line([(10, 7), (17, 5)], GOLD, 2)
    love.poly([(4, 8), (7, 5), (11, 7), (15, 5), (19, 8), (19, 12),
               (12, 19), (4, 12)], '#ED8A9E', '#9F5966')
    love.line([(6, 9), (8, 7), (10, 8)], '#FFD6D8', 2)
    love.line([(10, 16), (12, 17), (17, 12)], '#CF647D')
    for x, offset in ((6, 2), (11, 0), (16, 2)):
        path = [(x, 18+offset), (x+1, 15+offset), (x-1, 12+offset),
                (x-1, 9+offset), (x+1, 6+offset), (x+1, 4+offset)]
        steam.line([(a+1, b) for a, b in path], '#C0ABA3', 2)
        steam.line(path, '#FFF4DF', 2)
    chat.poly([(3, 6), (5, 4), (18, 4), (21, 7), (21, 14), (18, 17),
               (11, 17), (6, 20), (6, 17), (3, 15)], '#FFF2DA', '#876755')
    chat.line([(5, 15), (9, 16), (17, 16), (19, 14)], '#E9CDB2')
    for x in (7, 11, 15):
        chat.box(x, 10, x+1, 11, '#966B55')
    star_icon(star, 12, 12)
    doubt.oval(4, 3, 20, 20, '#EEE6F5', '#887B96')
    doubt.line([(8, 8), (10, 6), (14, 6), (16, 8), (16, 10), (12, 13),
                (12, 14)], '#876291', 2)
    doubt.box(11, 16, 12, 17, '#876291')
    smug.poly([(11, 3), (13, 8), (19, 11), (13, 13), (11, 19), (9, 14),
               (3, 11), (8, 9)], '#CB8ECA', '#805685')
    smug.line([(7, 10), (10, 10)], '#5C3969')
    smug.line([(12, 9), (14, 9)], '#5C3969')
    smug.line([(9, 12), (11, 13), (14, 11)], '#5C3969')
    smug.box(18, 4, 19, 5, GOLD)
    smug.dot(20, 17, PINK)
    return (sleep, note, love, steam, chat, star, doubt, smug)


def star_icon(canvas, x, y):
    canvas.poly([(x, y-9), (x+3, y-3), (x+9, y-2), (x+5, y+2),
                 (x+6, y+8), (x, y+5), (x-6, y+8), (x-5, y+2),
                 (x-9, y-2), (x-3, y-3)], '#F5C65F', '#A46C40')
    canvas.line([(x-7, y-1), (x-3, y-2), (x-1, y-5), (x, y-7)], '#FFF1BA')
    canvas.line([(x, y+3), (x+4, y+5), (x+4, y+2), (x+7, y-1)], '#E7A447')


def cup_icon(body, rim, drink, milk=False, tea_tag=False):
    cup = Pixels((24, 24))
    cup.oval(2, 17, 21, 21, '#E1C0A2', '#A58165')
    cup.line([(4, 18), (19, 18)], '#FFF0DA')
    cup.oval(15, 9, 22, 16, body, '#66504A')
    cup.oval(17, 11, 20, 14, (0, 0, 0, 0), '#AC886D')
    cup.poly([(3, 8), (18, 8), (17, 15), (14, 19), (8, 19),
              (5, 17)], body, '#694F44')
    cup.line([(5, 11), (6, 15), (8, 17)], rim, 2)
    cup.oval(3, 6, 18, 11, rim, '#805A4A')
    cup.oval(5, 7, 16, 10, drink)
    if milk:
        cup.poly([(7, 8), (8, 7), (10, 8), (12, 7), (14, 8), (12, 10),
                  (10, 10)], '#FFF0D1')
    if tea_tag:
        cup.line([(12, 9), (14, 11), (14, 14)], '#FFEDC6')
        cup.box(12, 13, 15, 16, '#FFD599', '#BA7958')
    return cup


def item_icons():
    cocoa = cup_icon('#C78971', '#F6DFBB', '#824D3A')
    for x, y, color in ((7, 7, WHITE), (11, 7, '#F8CDCA'), (13, 8, WHITE)):
        cocoa.box(x, y, x+2, y+1, color)
    cocoa.line([(9, 5), (8, 4), (9, 2)], '#EFDBC4')
    tea = cup_icon('#E7AF81', '#FFE0AE', '#B36937', tea_tag=True)
    tea.line([(11, 5), (11, 3), (12, 2)], '#F0D9C2')
    lemon = Pixels((24, 24))
    lemon.poly([(5, 5), (18, 5), (17, 18), (15, 21), (8, 21),
                (6, 18)], '#D8ECE6', '#658B8B')
    lemon.poly([(7, 10), (17, 10), (16, 18), (14, 20), (9, 20),
                (7, 17)], '#B5D7C6')
    lemon.line([(8, 8), (9, 18)], WHITE, 2)
    lemon.line([(15, 3), (17, 2), (17, 8)], '#78A485', 2)
    lemon.oval(12, 9, 21, 17, '#F9D971', '#B59C52')
    lemon.oval(14, 11, 19, 15, '#FFF0A2')
    lemon.line([(16, 11), (17, 15)], '#E6B966')
    lemon.box(10, 11, 12, 13, '#F6F5DB', '#AECDBB')
    coffee = cup_icon('#D5A08A', '#FFF1CF', '#A86D48', milk=True)
    coffee.line([(15, 4), (16, 2)], '#E7CFBF')

    cake, candy, macaron, pudding = [Pixels((24, 24)) for _ in range(4)]
    cake.oval(2, 16, 21, 21, '#E8D3BD', '#A7826C')
    cake.poly([(4, 12), (11, 6), (19, 10), (19, 17), (14, 19),
               (4, 17)], '#E4AE7F', '#90604F')
    cake.poly([(4, 12), (11, 6), (19, 10), (15, 13), (5, 14)], '#FFF0D9')
    cake.line([(5, 15), (14, 17), (18, 15)], '#ED8D96', 2)
    cake.line([(6, 13), (14, 15), (18, 13)], WHITE)
    cake.poly([(9, 7), (10, 4), (14, 4), (16, 6), (14, 9), (11, 10)], '#DF7185', '#A45163')
    cake.dot(11, 6, '#FFD3A4')
    cake.dot(14, 6, '#FFD3A4')
    cake.line([(11, 4), (12, 3), (15, 3)], LEAF)

    candy.poly([(8, 4), (15, 4), (19, 8), (19, 18), (17, 21),
                (6, 21), (4, 18), (4, 8)], '#C7E4E5', '#658589')
    candy.line([(5, 10), (5, 17), (7, 19)], '#F6FCED')
    candy.box(7, 2, 16, 5, '#B8825B', '#79533D')
    candy.line([(8, 3), (15, 3)], '#EAC194')
    pixel_star(candy, 9, 10, GOLD, '#C09351')
    pixel_star(candy, 14, 12, PINK, '#BD7F87')
    pixel_star(candy, 10, 17, BLUE, '#6795A0')
    candy.dot(16, 18, WHITE)

    macaron.oval(2, 16, 21, 20, '#D1B39C')
    macaron.oval(3, 10, 20, 18, '#74A5B9', '#507181')
    macaron.oval(3, 9, 20, 15, '#FFF3D8', '#A78D88')
    macaron.oval(3, 5, 20, 13, '#9BCFE3', '#507181')
    macaron.line([(5, 9), (8, 7), (14, 6), (17, 7)], '#D6ECED', 2)
    for x, y in ((6, 11), (9, 12), (14, 11), (17, 11), (7, 16), (12, 16), (16, 16)):
        macaron.dot(x, y, '#54869D')

    pudding.oval(2, 16, 21, 21, '#E9D4B5', '#A58064')
    pudding.poly([(6, 6), (17, 6), (20, 16), (17, 19), (6, 19),
                  (3, 16)], '#F5CC7D', '#A77146')
    pudding.line([(7, 9), (6, 14), (8, 16)], '#FFE6A5', 2)
    pudding.oval(6, 4, 17, 9, '#BD7947', '#8F5639')
    pudding.line([(7, 8), (8, 11), (10, 10), (11, 9), (15, 9),
                  (17, 11), (18, 10)], '#C4864D', 2)
    pudding.line([(9, 5), (14, 5)], '#E6A363')
    return (cocoa, tea, lemon, coffee, cake, candy, macaron, pudding)


def hud_icons():
    mood, energy, cookie, bond, pat, room, day_cycle = [Pixels((24, 24)) for _ in range(7)]
    mood.oval(3, 3, 20, 20, '#FFCF86', '#AE7043')
    mood.oval(4, 4, 18, 17, '#FFE3A7')
    for x in (8, 14):
        mood.box(x, 8, x+1, 10, '#805340')
    mood.line([(8, 12), (10, 14), (13, 14), (15, 12)], '#805340')
    mood.line([(6, 12), (7, 12)], PINK)
    mood.line([(16, 12), (17, 12)], PINK)
    energy.poly([(12, 2), (5, 13), (11, 13), (9, 21), (19, 9),
                 (12, 9), (15, 2)], '#F7C662', '#AD7147')
    energy.line([(12, 4), (8, 11), (11, 11)], '#FFF0AC', 2)
    cookie.oval(3, 3, 20, 20, '#D99D62', '#875839')
    cookie.oval(4, 4, 18, 17, '#E8B679')
    for x, y in ((7, 8), (12, 6), (15, 10), (9, 12), (12, 16), (16, 14)):
        cookie.box(x, y, x+1, y+1, '#976045')
    cookie.dot(7, 14, CREAM)

    thirst = cup_icon('#81BACB', '#E5F4E8', '#BBDBD8')
    thirst.line([(9, 12), (8, 14), (10, 16), (12, 14), (11, 12)], '#E6F5ED')
    star_icon(bond, 12, 12)
    heart(bond, 12, 12, '#F18FA3', '#B66872')
    pat.poly([(5, 12), (7, 11), (9, 13), (9, 5), (10, 3), (12, 4),
              (12, 9), (14, 6), (16, 7), (16, 9), (18, 8), (20, 9),
              (19, 16), (16, 20), (10, 20), (8, 17)], '#FFDCBC', '#9D6452')
    pat.line([(11, 5), (11, 12), (9, 14)], '#FFF1D7')
    pat.line([(11, 18), (16, 18), (18, 15)], '#F3B6A0')
    pat.dot(5, 7, GOLD)
    pat.dot(18, 4, GOLD)

    room.poly([(3, 6), (9, 4), (15, 6), (20, 4), (20, 17), (14, 19),
               (9, 17), (3, 19)], '#EBD7AA', '#8D6950')
    room.line([(9, 5), (9, 16)], '#B99C76')
    room.line([(15, 7), (15, 17)], '#BEA37B')
    room.line([(5, 15), (8, 12), (11, 14), (14, 12), (18, 12)], LEAF, 2)
    room.oval(13, 6, 17, 10, '#DF8D89', '#A76161')
    room.dot(15, 8, WHITE)

    day_cycle.oval(3, 8, 11, 16, '#F9D27D', '#BD8450')
    for x, y in ((7, 5), (7, 18), (1, 12), (13, 12), (3, 7), (3, 17), (11, 7), (11, 17)):
        day_cycle.dot(x, y, '#C48950')
    day_cycle.poly([(18, 5), (16, 9), (16, 12), (18, 15), (21, 15),
                    (20, 17), (17, 18), (14, 17), (13, 14), (13, 10),
                    (15, 7)], '#B6B8DB', '#7B7196')
    day_cycle.dot(21, 7, '#F3CA7F')
    day_cycle.dot(20, 10, '#C9A8C8')
    return (mood, energy, cookie, thirst, bond, pat, room, day_cycle)


def extra_icons():
    note_unread, autonomy_on, craving_bubble, sfx_on, sfx_mute = [Pixels((24, 24)) for _ in range(5)]
    note_unread.poly([(4, 3), (16, 3), (20, 7), (20, 21), (4, 21)], '#FFF0C8', '#9B724C')
    note_unread.line([(7, 9), (16, 9)], '#C79A64')
    note_unread.line([(7, 12), (14, 12)], '#C79A64')
    note_unread.line([(7, 15), (12, 15)], '#C79A64')
    note_unread.oval(15, 14, 22, 21, '#E96D7A', '#A34D5A')
    note_unread.dot(18, 17, '#FFD6D8')
    star_icon(autonomy_on, 11, 10)
    autonomy_on.line([(12, 18), (15, 21), (21, 7)], '#6BA36B', 3)
    autonomy_on.dot(12, 18, '#D8F0D2')
    craving_bubble.poly([(3, 4), (18, 4), (21, 7), (21, 15), (18, 18),
                         (10, 18), (6, 21), (6, 18), (3, 16)], '#FFF4DA', '#8C6A55')
    craving_bubble.oval(8, 8, 16, 16, '#F6A6B2', '#A85F6D')
    craving_bubble.line([(10, 9), (11, 12), (9, 13)], '#FFD6D8')
    for sprite in (sfx_on, sfx_mute):
        sprite.poly([(3, 9), (7, 9), (12, 5), (12, 18), (7, 14), (3, 14)], '#8DB8A4', '#4F7D6B')
        sprite.box(5, 11, 7, 13, '#D7EFE2')
    for radius in (4, 7):
        sfx_on.line([(13, 12-radius), (13, 12+radius)], '#7FA895')
    sfx_mute.line([(14, 8), (20, 16)], '#B56A6A', 2)
    sfx_mute.line([(20, 8), (14, 16)], '#B56A6A', 2)
    return (note_unread, autonomy_on, craving_bubble, sfx_on, sfx_mute,
            Pixels((24, 24)), Pixels((24, 24)), Pixels((24, 24)))


def v4_icons():
    tea = cup_icon('#A6C5A0', '#FDF2CA', '#BF862E')
    for x, y in ((8, 7), (11, 8), (14, 7)):
        tea.dot(x, y, '#FFF0A1')
    tea.line([(9, 5), (10, 3), (9, 2)], '#EBC79B')
    pie, cookie, berry, paw, quilt, oven, books = [Pixels((24, 24)) for _ in range(7)]
    pie.oval(2, 17, 21, 21, '#DDCFB6', '#9A7C66')
    pie.poly([(3, 11), (11, 5), (20, 10), (19, 16), (14, 19), (4, 17)], '#D58B57', '#895839')
    pie.poly([(4, 11), (11, 6), (19, 10), (14, 14), (6, 14)], '#CB6871')
    pie.line([(6, 11), (14, 8), (18, 10)], '#FFE0A1', 2)
    pie.line([(8, 9), (13, 13), (17, 12)], '#F6BE84', 2)
    pie.line([(5, 15), (14, 16), (18, 14)], '#F6CB91')
    star_icon(cookie, 12, 12)
    for x, y in ((8, 11), (11, 8), (13, 12), (11, 15), (15, 10)):
        cookie.dot(x, y, '#B9814F')
    berry.poly([(5, 8), (10, 5), (16, 6), (20, 10), (18, 15), (12, 21),
               (8, 20), (5, 15)], '#D85F67', '#904456')
    berry.poly([(6, 9), (10, 8), (9, 5), (13, 6), (16, 3), (16, 7),
               (20, 8), (15, 9), (13, 11), (10, 9)], LEAF, '#537452')
    berry.line([(7, 11), (8, 14), (10, 16)], '#F5948F')
    for x, y in ((8, 10), (12, 12), (16, 11), (10, 15), (15, 15), (12, 18)):
        berry.dot(x, y, '#FFD594')
    paw.oval(6, 12, 17, 21, '#EC9AAE', '#B26A79')
    paw.line([(9, 15), (12, 14), (14, 15)], '#FFD3D9')
    for x, y in ((3, 8), (7, 4), (13, 4), (18, 8)):
        paw.oval(x, y, x+4, y+5, '#F4A5B5', '#B26A79')
    quilt.poly([(5, 5), (20, 7), (19, 19), (4, 21), (2, 18), (3, 8)], '#E6B66D', '#966743')
    quilt.poly([(5, 6), (19, 8), (17, 17), (5, 19), (3, 17)], '#F5D993')
    pixel_star(quilt, 11, 12, WHITE)
    quilt.line([(4, 19), (16, 18), (18, 16)], '#FFEEB6')
    oven.box(3, 4, 20, 20, '#B78062', INK)
    oven.box(4, 5, 19, 8, '#F5D7AD', '#A47050')
    for x in (7, 11, 15):
        oven.dot(x, 6, INK)
    oven.box(6, 10, 17, 17, '#E99D59', '#7B5244')
    oven.box(7, 14, 16, 16, '#F7C978')
    oven.line([(7, 11), (16, 11)], WHITE)
    oven.dot(11, 14, '#AE6751')
    books.box(3, 4, 20, 19, WOOD, INK)
    books.box(4, 5, 19, 17, '#E6B589')
    for x, y, color in ((6, 7, '#A8B594'), (9, 6, '#CE8E8A'), (12, 8, '#83A4AC'), (15, 6, '#E9CF9C')):
        books.box(x, y, x+2, 16, color, '#896C57')
        books.dot(x+1, y+2, CREAM)
    books.box(3, 17, 20, 19, WOOD_HIGH, WOOD_DARK)
    return tea, pie, cookie, berry, paw, quilt, oven, books


def build_icons():
    sheet = Pixels((192, 120))
    cells = {}
    rows = (
        (status_icons(), ('sleep', 'music', 'heart', 'steam', 'chat', 'star', 'confused', 'smug')),
        (item_icons(), ('hot_cocoa', 'black_tea', 'lemon_water', 'coffee', 'strawberry_cake',
                        'star_candy', 'macaron', 'pudding')),
        (hud_icons(), ('mood', 'energy', 'satiety', 'hydration', 'bond_level', 'pat', 'map', 'day_cycle')),
        (extra_icons(), ('note_unread', 'autonomy_on', 'craving_bubble', 'sfx_on',
                         'sfx_mute', '', '', '')),
        (v4_icons(), ('osmanthus_tea', 'strawberry_pie', 'star_cookie', 'fresh_strawberry',
                      'cat_paw', 'quilt', 'oven', 'bookshelf')),
    )
    for row, (icons, names) in enumerate(rows):
        for col, (icon, name) in enumerate(zip(icons, names)):
            sheet.paste(icon.image, col * 24, row * 24)
            if name:
                cells[name] = {'row': row, 'col': col}
    return sheet.image, cells


GRASS = '#B2C589'
GRASS_DARK = '#96AE72'
GRASS_LIGHT = '#C7D498'
YARD_SKY = '#C5DFDA'


def lawn_tile(variant):
    lawn = Pixels((16, 16))
    lawn.box(0, 0, 15, 15, GRASS)
    for x, y in ((3, 5), (11, 11), (7, 2)) if variant else ((10, 5), (4, 11), (13, 13)):
        lawn.line([(x, y), (x+1, y-1)], GRASS_DARK)
        lawn.dot(x+1, y, GRASS_LIGHT)
    lawn.line([(2, 14 if variant else 2), (4, 14 if variant else 2)], '#BCCA8F')
    return lawn


def garden_path(variant):
    tile = lawn_tile(variant)
    rocks = (((1, 9, 7, 14), (8, 6, 14, 12), (4, 1, 10, 5)) if variant else
             ((1, 4, 6, 10), (7, 2, 14, 8), (7, 10, 13, 14)))
    for x0, y0, x1, y1 in rocks:
        tile.poly([(x0, y0+1), (x0+2, y0), (x1-1, y0), (x1, y0+2),
                   (x1, y1-1), (x1-2, y1), (x0+1, y1), (x0, y1-1)],
                  '#D5C6A9', '#9D947B')
        tile.line([(x0+2, y0+1), (x1-2, y0+1)], '#F2DEC1')
    return tile


def porch_tile(stone):
    tile = lawn_tile(0)
    base = '#C9C4AC' if stone else '#C5986F'
    line = '#EFF0CF' if stone else '#F0D3A6'
    for y in (1, 6, 11):
        tile.box(1, y, 14, y+3, base, '#857763')
        tile.line([(2, y+1), (13, y+1)], line)
    return tile


def fence_tile(vertical=False):
    tile = lawn_tile(vertical)
    if vertical:
        tile.box(7, 0, 10, 15, '#D7AC80', '#9D714E')
        tile.line([(7, 0), (7, 15)], '#F0CAA0')
        tile.box(5, 5, 11, 10, '#C08A5E', WOOD_DARK)
        tile.line([(6, 5), (10, 5)], '#F0CAA0')
    else:
        tile.box(0, 5, 15, 7, '#D8AD7E', '#A37955')
        tile.box(0, 10, 15, 12, '#C8966A', '#A37955')
        for x in (1, 9):
            tile.poly([(x, 3), (x+1, 2), (x+3, 4), (x+3, 14), (x, 14)],
                      '#D9AB7E', '#9D6F4F')
            tile.line([(x+1, 5), (x+1, 13)], '#E7C094')
    return tile


def wildflower_tile(colors, variant):
    tile = lawn_tile(variant)
    for (x, y), color in zip(((4, 8), (8, 11), (11, 6), (13, 10)), colors):
        tile.line([(x, y+1), (x-1, y+4)], LEAF)
        tile.dot(x-1, y+2, LEAF_HIGH)
        tile.box(x-1, y, x+1, y, color)
        tile.dot(x, y-1, color)
        tile.dot(x, y, '#F2CE8E')
    return tile


def yard_horizon(variant):
    tile = Pixels((16, 16))
    tile.box(0, 0, 15, 15, YARD_SKY)
    tile.poly([(0, 9), (3, 7-variant), (7, 8+variant), (11, 6+variant),
               (15, 9), (15, 15), (0, 15)], '#9EBBA8')
    tile.poly([(0, 13), (4, 11), (7, 12), (10, 10-variant), (15, 13),
               (15, 15), (0, 15)], '#A6BC8E')
    tile.line([(0, 15), (15, 15)], '#ADBF89')
    return tile


def build_yard_night_sky(width, height):
    """Two backgrounds stacked vertically for clear and overcast nights."""
    sky = Pixels((width, height * 2))
    stars = random.Random(226)
    for row in range(2):
        band = Pixels((width // 2, height // 2))
        right, bottom = band.image.width - 1, band.image.height - 1
        colors = (('#111D40', '#192850', '#253763', '#354974', '#465A7C'),
                  ('#1D263E', '#27324B', '#313B52', '#3B455A', '#485366'))[row]
        for i, y in enumerate((0, 10, 20, 29, 36)):
            band.box(0, y, right, bottom, colors[i])
        if row == 0:
            for i in range(76):
                x, y = stars.randrange(3, right - 2), stars.randrange(2, 38)
                band.dot(x, y, ('#607399', '#8F9FC5', '#C1D0EC')[i % 3])
            for x, y in ((24, 12), (80, 9), (220, 20), (243, 9), (291, 8), (304, 27)):
                band.line([(x - 1, y), (x + 1, y)], '#7189B8')
                band.line([(x, y - 1), (x, y + 1)], '#7189B8')
                band.dot(x, y, '#F1EBCD')
            clouds = ((46, 32), (187, 35), (278, 32))
            cloud_colors = ('#354872', '#435780')
        else:
            clouds = ((-10, 6), (27, 18), (78, 7), (131, 22), (172, 10),
                      (219, 26), (259, 9), (301, 15))
            cloud_colors = ('#39445A', '#465269')
        for x, y in clouds:
            band.poly([(x, y + 7), (x + 4, y + 5), (x + 13, y + 5),
                       (x + 17, y + 2), (x + 29, y + 2), (x + 33, y),
                       (x + 45, y), (x + 49, y + 3), (x + 57, y + 3),
                       (x + 65, y + 7)], cloud_colors[0])
            band.line([(x + 17, y + 2), (x + 28, y + 2)], cloud_colors[1])
        far = [36, 34, 35, 33, 32, 34, 36, 35, 33, 32, 35, 36, 34, 33, 35, 36, 37]
        near = [43, 42, 42, 40, 42, 41, 43, 42, 41, 43, 40, 39, 41, 43, 42, 40, 41]
        band.poly([(i * right // 16, y) for i, y in enumerate(far)] +
                  [(right, bottom), (0, bottom)], '#536982')
        band.poly([(i * right // 16, y) for i, y in enumerate(near)] +
                  [(right, bottom), (0, bottom)], '#718982')
        for x in range(0, right, 7):
            y = 43 + (x * 17) % 3
            band.box(x, y, x + 1, y + 1, '#7D9584')
        band.box(0, bottom - 1, right, bottom, '#98AD83')
        band.line([(0, bottom), (right, bottom)], '#A6BA85')
        sky.paste(scaled(band.image), 0, row * height)
    return sky.image


def build_moon_sheet():
    """64 phase samples, starting at new moon and waxing on the right."""
    sheet = Pixels((MOON_FRAME * MOON_COLS, MOON_FRAME * MOON_COLS))
    for frame in range(1, MOON_COLS ** 2):
        angle = math.tau * frame / MOON_COLS ** 2
        phase_cos = math.cos(angle)
        waxing = frame <= MOON_COLS ** 2 // 2
        image = Pixels((24, 24))
        glow = round(80 * (1 - phase_cos) / 2)
        image.oval(0, 0, 23, 23, (163, 191, 255, glow // 4))
        image.oval(2, 2, 21, 21, (189, 211, 255, glow // 2))
        for y in range(4, 20):
            dy = y - 11.5
            edge = math.sqrt(8 ** 2 - dy ** 2)
            for x in range(4, 20):
                dx = x - 11.5
                if abs(dx) > edge:
                    continue
                lit = (dx if waxing else -dx) >= phase_cos * edge
                if not lit:
                    image.dot(x, y, (122, 153, 204, glow // 4))
                    continue
                crater = ((x - 9) ** 2 + (y - 9) ** 2 <= 5 or
                          (x - 15) ** 2 + (y - 13) ** 2 <= 6 or (x, y) in ((10, 16), (14, 7)))
                color = '#E1C98D' if crater else '#FFF1BB'
                if abs(dx) >= edge - 1 or abs(dy) > 7:
                    color = '#EAD8A4' if dy > 0 else '#FFF8D9'
                image.dot(x, y, color)
        sheet.paste(scaled(image.image), frame % MOON_COLS * MOON_FRAME, frame // MOON_COLS * MOON_FRAME)
    return sheet.image


def build_yard_tiles():
    sky_top, sky_low = Pixels((16, 16)), Pixels((16, 16))
    sky_top.box(0, 0, 15, 15, '#B8D7D7')
    sky_low.box(0, 0, 15, 15, YARD_SKY)
    cloudy = Pixels((16, 16))
    cloudy.paste(sky_low.image, 0, 0)
    cloudy.poly([(1, 9), (3, 7), (5, 7), (7, 4), (10, 5), (11, 7),
                 (14, 7), (15, 9)], '#E1ECE0')
    hedge = lawn_tile(0)
    for x, y in ((0, 6), (5, 4), (10, 7)):
        hedge.oval(x, y, x+7, y+7, '#819C6C', '#6E8D62')
        hedge.dot(x+3, y+2, '#B6C58D')
    loam = lawn_tile(1)
    loam.oval(2, 5, 13, 12, '#B29D78')
    loam.line([(5, 7), (8, 7)], '#CFB68B')
    tiles = {
        0: lawn_tile(0), 1: lawn_tile(1), 2: garden_path(0), 3: garden_path(1),
        4: porch_tile(True), 5: porch_tile(False), 6: fence_tile(), 7: fence_tile(True),
        8: hedge, 9: wildflower_tile(('#FFF1B0', GOLD, CREAM, '#F6D087'), 0),
        10: wildflower_tile((PINK, '#F7CCD0', WHITE, PINK), 1),
        11: wildflower_tile((WHITE, CREAM, WHITE, CREAM), 0), 12: loam,
        16: sky_top, 17: sky_low, 18: yard_horizon(0), 19: yard_horizon(1), 20: cloudy,
        21: wildflower_tile((BLUE, '#C2D5E3', WHITE, '#C2CEC9'), 1),
    }
    sheet = Pixels((256, 128))
    for index, tile in tiles.items():
        sheet.paste(scaled(tile.image), index % 8 * TILE_SIZE, index // 8 * TILE_SIZE)
    return sheet.image


HOUSE_WINDOWS = (
    (23, 22, 27, 11, 2), (82, 22, 27, 11, 2),
    (11, 41, 34, 16, 3), (94, 41, 25, 16, 2),
)


def facade_glass():
    """The same integer pane interiors drive the painted glass and night masks."""
    for left, top, width, height, panes in HOUSE_WINDOWS:
        start = left + 2
        for index in range(panes):
            end = left + (index+1) * (width-2) // panes
            yield start, top+2, end-start, height-3
            start = end + 1


def exterior_house():
    house = Pixels((128, 64))
    house.oval(2, 54, 127, 63, (79, 60, 42, 87))
    house.box(6, 16, 122, 59, '#DBAB79', WOOD_DARK)
    for y in range(17, 58, 4):
        house.line([(7, y), (121, y)], '#B9815B')
        house.line([(7, y+1), (121, y+1)], '#E7B990')
        x = 12 + (y*13) % 96
        house.line([(x, y+2), (x+8, y+2)], '#D29F70')
    for x in (7, 119):
        house.box(x, 18, x+3, 58, '#BD845C', WOOD_DARK)
        house.line([(x+1, 20), (x+1, 57)], '#E7B58A')

    roof = Pixels((128, 23))
    shingle_pattern(roof, 0, 0, 128, 23, light='#B8754D', dark='#8E5239')
    slope = [(0, 19), (22, 7), (46, 3), (85, 3), (105, 7), (127, 19), (124, 22), (3, 22)]
    mask = Pixels((128, 23))
    mask.poly(slope, '#FFFFFFFF')
    roof.image.putalpha(mask.image.getchannel('A'))
    house.box(96, 2, 108, 17, '#A87458', WOOD_DARK)
    house.box(94, 0, 110, 3, '#D7A480', WOOD_DARK)
    house.paste(roof.image, 0, 0)
    house.line(slope + [slope[0]], WOOD_DARK)
    house.line([(6, 18), (25, 9), (47, 5), (84, 5), (104, 9), (121, 18)], '#DBA174')
    house.line([(4, 20), (123, 20)], '#E3AF7A', 2)

    house.box(6, 35, 123, 39, '#BA7D55', WOOD_DARK)
    house.line([(7, 35), (122, 35)], '#EBC39C', 2)
    for x in range(10, 122, 8):
        house.line([(x, 38), (x, 40)], '#926647')

    for left, top, width, height, _ in HOUSE_WINDOWS:
        house.box(left-1, top-1, left+width+1, top+height, WOOD_DARK)
        house.box(left, top, left+width, top+height-1, WHITE)
        house.line([(left-1, top+height), (left+width+1, top+height)], '#F3D5AE')
    for x, y, w, h in facade_glass():
        house.box(x, y, x+w-1, y+h-1, '#829FA1')
        house.box(x, y, x+w-1, y+2, '#B6CEBD')
        house.line([(x+1, y+h-2), (x+w-2, y+3)], '#B6CFC7')
        house.dot(x+1, y+1, '#EBE5CC')

    house.box(46, 55, 66, 60, '#8B5B41', WOOD_DARK)
    house.poly([(47, 57), (47, 45), (50, 40), (53, 38), (61, 38),
                (65, 41), (67, 46), (67, 57)], '#F2CAA0', WOOD_DARK)
    house.poly([(50, 57), (50, 46), (52, 42), (56, 40), (61, 41),
                (64, 45), (64, 57)], '#B87E52', '#875439')
    for x in (53, 57, 61):
        house.line([(x, 44), (x, 55)], '#CC9565')
    house.box(59, 49, 61, 51, '#FFD297', '#936642')
    house.box(45, 58, 68, 61, '#D8AC83', WOOD_DARK)
    house.line([(46, 59), (67, 59)], '#F5D0A3')
    house.line([(9, 58), (44, 58)], '#A67354')
    house.line([(69, 58), (119, 58)], '#A67354')
    return house.image


SIGN_GLYPHS = (
    ('011110', '010010', '011110', '010000', '011110', '111111'),  # 星
    ('010111', '111100', '010111', '111101', '010111', '100101'),  # 糖
    ('001000', '000000', '011110', '000100', '001000', '010111'),  # 之
    ('001000', '111111', '100001', '011110', '101010', '011101'),  # 家
)


def house_sign():
    sign = Pixels((16, 16))
    sign.box(6, 11, 9, 15, '#A56D46', WOOD_DARK)
    sign.box(0, 0, 15, 13, WOOD_DARK, INK)
    sign.line([(1, 0), (14, 0)], '#D49D6A')
    for index, glyph in enumerate(SIGN_GLYPHS):
        for y, row in enumerate(glyph):
            for x, pixel in enumerate(row):
                if pixel == '1':
                    sign.dot(1 + (index%2)*8 + x, 1 + (index//2)*6 + y, '#FFF3D1')
    return sign.image


def wind_chime(swing):
    chime = Pixels((16, 16))
    chime.line([(8, 0), (8, 2), (8+swing, 5)], '#A77256')
    chime.poly([(4+swing, 5), (8+swing, 3), (12+swing, 5), (11+swing, 6),
                (5+swing, 6)], '#EDD1A1', WOOD_DARK)
    for x, end, color in ((5, 11, '#ECC387'), (8, 13, '#ADCACE'), (11, 10, '#EDB0A5')):
        chime.line([(x+swing, 6), (x+2*swing, end)], '#927756')
        chime.line([(x+2*swing, 8), (x+2*swing, end)], color, 2)
        chime.dot(x+2*swing, end, '#AB825B')
    chime.poly([(8+2*swing, 11), (10+2*swing, 13), (8+2*swing, 15),
                (6+2*swing, 13)], GOLD, '#A07A50')
    return chime.image


def gazebo_prop():
    gazebo = Pixels((64, 64))
    gazebo.oval(1, 48, 62, 62, (68, 63, 39, 74))
    gazebo.poly([(6, 45), (56, 45), (61, 53), (57, 58), (6, 58), (3, 53)], '#CDAB80', WOOD_DARK)
    gazebo.line([(7, 47), (53, 47)], '#EAC598')
    gazebo.line([(5, 53), (58, 53)], '#A67E5A')
    gazebo.line([(7, 56), (55, 56)], '#EAD1A7')
    for x in (15, 47):
        gazebo.box(x, 23, x+3, 46, '#AA7957', WOOD_DARK)
    gazebo.box(18, 33, 45, 40, '#B77C52', WOOD_DARK)
    gazebo.line([(19, 35), (44, 35)], '#E0AB7E')
    gazebo.box(16, 40, 47, 43, '#D4A071', WOOD_DARK)
    gazebo.line([(18, 41), (45, 41)], '#F3C796')
    for x in (8, 52):
        gazebo.box(x, 22, x+3, 54, '#CE9567', WOOD_DARK)
        gazebo.line([(x+1, 26), (x+1, 52)], '#EAC08E')
        gazebo.box(x-1, 52, x+4, 54, WOOD_DARK)
    gazebo.line([(10, 29), (15, 24)], WOOD_DARK, 2)
    gazebo.line([(52, 29), (46, 24)], WOOD_DARK, 2)
    roof = Pixels((64, 26))
    shingle_pattern(roof, 0, 0, 64, 26, light='#BA835F', dark='#9F6348')
    outline = [(1, 22), (18, 9), (32, 2), (47, 10), (62, 22), (57, 25), (6, 25)]
    shape = Pixels((64, 26))
    shape.poly(outline, '#FFFFFFFF')
    roof.image.putalpha(shape.image.getchannel('A'))
    gazebo.paste(roof.image, 0, 0)
    gazebo.line(outline+[outline[0]], WOOD_DARK)
    gazebo.line([(3, 22), (59, 22)], '#E1AF82', 2)
    gazebo.line([(14, 16), (32, 4), (51, 17)], '#E1AA7B')
    gazebo.dot(32, 2, GOLD)
    return gazebo.image


def osmanthus_prop():
    tree = Pixels((48, 48))
    tree.oval(3, 37, 45, 47, (57, 67, 38, 92))
    tree.poly([(18, 43), (21, 34), (20, 26), (26, 26), (28, 38), (32, 44),
               (27, 45), (24, 42), (20, 45)], '#A27652', '#735943')
    tree.line([(24, 30), (25, 41)], '#CB9B69', 2)
    for x, y, w, h, color in ((2, 17, 22, 18, '#779263'), (18, 15, 28, 22, '#779662'),
                               (5, 8, 25, 23, '#8AA36D'), (23, 7, 22, 22, '#88A066'),
                               (12, 2, 23, 23, '#9CB278'), (12, 11, 22, 23, '#9FB578')):
        tree.oval(x, y, x+w, y+h, color, '#698355')
    for x, y in ((6, 22), (9, 13), (13, 18), (16, 8), (18, 27), (22, 14), (25, 7),
                 (25, 21), (30, 12), (31, 28), (36, 18), (40, 12), (41, 24), (11, 27)):
        tree.dot(x, y-1, '#FFF0A2')
        tree.box(x-1, y, x+1, y, '#EEC771')
        tree.dot(x, y+1, '#D5A858')
        tree.dot(x+1, y+2, '#AFC276')
    return tree.image


def berry_patch(stage):
    bed = Pixels((48, 32))
    bed.oval(1, 21, 47, 31, (74, 55, 34, 70))
    bed.poly([(4, 7), (42, 7), (47, 12), (47, 26), (42, 29), (5, 29),
              (1, 26), (1, 12)], '#B77F55', WOOD_DARK)
    bed.poly([(4, 9), (42, 9), (45, 13), (45, 24), (41, 26), (6, 26),
              (3, 24), (3, 13)], '#9F7859', '#DBA879')
    for y in (14, 21):
        bed.line([(4, y), (43, y)], '#B68A66')
        bed.line([(5, y+4), (42, y+4)], '#87664F')
    for index, (x, y) in enumerate(( (8, 14), (16, 14), (24, 14), (32, 14), (40, 14),
                                     (8, 22), (16, 22), (24, 22), (32, 22), (40, 22) )):
        lift = 1 if stage else 0
        bed.line([(x, y+1), (x, y-2-lift)], '#5E7643')
        bed.poly([(x, y), (x-4, y-2-lift), (x-3, y-3-lift), (x-1, y-3),
                  (x, y-1), (x+1, y-4), (x+4, y-3-lift), (x+2, y-1)], LEAF, '#526C43')
        bed.dot(x+2, y-3, LEAF_HIGH)
        if stage == 1:
            bed.box(x-1, y-3, x+1, y-2, '#FFF3D8')
            bed.dot(x, y-2, '#EAC371')
        elif stage == 2:
            offset = index % 2
            bed.poly([(x-2+offset, y-1), (x+2+offset, y-1), (x+2+offset, y+1),
                      (x+offset, y+3), (x-2+offset, y+1)], '#D95E64', '#A55054')
            bed.dot(x+offset, y, '#FFD5AA')
    bed.line([(3, 27), (43, 27)], '#E3B387')
    return bed.image


def yard_tea_prop():
    table = Pixels((32, 32))
    table.oval(1, 20, 31, 29, (81, 63, 43, 72))
    for x in (8, 23):
        table.line([(x, 15), (x, 27)], WOOD_DARK, 3)
        table.line([(x, 19), (x, 26)], WOOD_HIGH)
    table.oval(1, 9, 30, 21, '#BF8258', WOOD_DARK)
    table.oval(1, 8, 30, 18, '#EDC094', WOOD_DARK)
    table.line([(4, 12), (11, 10), (19, 10), (27, 12)], '#FDE0B6')
    table.oval(8, 5, 14, 11, '#D7A683', WOOD_DARK)
    table.oval(9, 6, 12, 9, '#F1CA9F')
    table.oval(11, 5, 19, 12, '#95AE98', '#668278')
    table.poly([(18, 8), (22, 5), (21, 8), (18, 10)], '#95AE98', '#668278')
    table.dot(15, 4, GOLD)
    table.oval(17, 11, 26, 16, WHITE, '#BA987E')
    for x, y in ((20, 13), (23, 13), (22, 14)):
        table.dot(x, y, '#C86168')
        table.dot(x, y-1, '#71935D')
    table.oval(5, 12, 11, 16, '#FFF0D6', '#A78063')
    table.line([(6, 13), (9, 13)], '#B37954')
    return table.image


def build_yard_props():
    return pack_props((512, 512), (
        ('house_exterior', exterior_house(), (0, 0)),
        ('gazebo', gazebo_prop(), (256, 0)),
        ('osmanthus_tree', osmanthus_prop(), (384, 0)),
        ('house_sign', house_sign(), (0, 128)),
        ('wind_chime_left', wind_chime(-1), (32, 128)),
        ('wind_chime_right', wind_chime(1), (64, 128)),
        ('yard_tea_table', yard_tea_prop(), (96, 128)),
        ('strawberry_patch_seed', berry_patch(0), (160, 128)),
        ('strawberry_patch_flower', berry_patch(1), (256, 128)),
        ('strawberry_patch_ripe', berry_patch(2), (352, 128)),
    ))


ROOM_TILES = 'world-tileset-room.png'
ROOM_PROPS = 'world-props-room.png'
YARD_TILES = 'world-tileset-courtyard.png'
YARD_NIGHT = 'world-courtyard-night-sky.png'
MOON_SHEET = 'world-moon-sheet.png'
MOON_FRAME, MOON_COLS = 48, 8
YARD_PROPS = 'world-props-courtyard.png'
CHARACTER_FILE = 'world-xingtang-sheet.png'
ICONS_FILE = 'world-fx-icons.png'
CAT_FILE = 'world-cat-sheet.png'

ZONE_SPECS = {
    'room_home_01': ('星糖的一楼客厅', ROOM_SIZE, (8, 6), 'world-map-room01.json'),
    'room_2f_01': ('星糖的二楼卧室', ROOM_SIZE, (8, 6), 'world-map-room02.json'),
    'rooftop_01': ('暖木屋顶晒台', ROOM_SIZE, (8, 7), 'world-map-rooftop01.json'),
    'courtyard_01': ('星糖之家与小庭院', (20, 15), (9, 6), 'world-map-courtyard01.json'),
}

ANCHOR_LAYOUTS = {
    'room_home_01': {
        'bookshelf': ((3, 3), 'up', '原木书墙', 'browsing_books'),
        'window_nook': ((8, 3), 'down', '落地窗软垫', 'reading'),
        'wall_poster_slot': ((10, 3), 'up', '群日报纪念画框', 'idle_up'),
        'tea_bar': ((11, 3), 'down', '糖果茶吧台', 'drinking_tea'),
        'kitchen_oven': ((13, 3), 'up', '小厨房和烤箱', 'baking'),
        'stairs_up': ((12, 6), 'right', '上二楼木梯', 'idle_right'),
        'computer_desk': ((4, 8), 'up', '星糖的电脑桌', 'typing_chat'),
        'art_easel': ((12, 8), 'up', '梗图画架', 'drawing_meme'),
        'center_rug': ((8, 6), 'down', '星星地毯', 'idle_down'),
        'door_mat': ((8, 10), 'down', '玄关门垫', 'idle_down'),
    },
    'room_2f_01': {
        'bed': ((3, 3), 'down', '柔软小床', 'sleeping'),
        'skylight': ((6, 3), 'up', '星空天窗', 'stargazing'),
        'attic_corner': ((11, 3), 'down', '奶白窗与毛绒角落', 'sitting_rest'),
        'ladder_up': ((4, 9), 'left', '屋顶木梯', 'idle_left'),
        'center_rug': ((8, 6), 'down', '星星地毯', 'idle_down'),
        'door_mat': ((13, 6), 'down', '一楼楼梯口', 'idle_down'),
    },
    'rooftop_01': {
        'quilt_rack': ((8, 7), 'up', '星星棉被晒架', 'sunning_quilt'),
        'rooftop_bench': ((5, 7), 'left', '暖木长凳', 'sitting_rest'),
        'center_rug': ((8, 8), 'down', '晒台中心', 'idle_down'),
        'door_mat': ((12, 8), 'down', '下楼木梯口', 'idle_down'),
    },
    'courtyard_01': {
        'house_sign': ((8, 5), 'up', '星糖之家', 'idle_up'),
        'wind_chime': ((11, 4), 'up', '屋檐小风铃', 'ringing_chime'),
        'osmanthus_tree': ((4, 5), 'left', '金桂树', 'shaking_tree'),
        'gazebo': ((3, 10), 'up', '暖木小凉亭', 'gazebo_tea'),
        'yard_tea_table': ((9, 6), 'left', '晴天小茶桌', 'gazebo_tea'),
        'cat_lawn': ((9, 10), 'down', '小团子的草坪', 'petting_cat'),
        'strawberry_patch': ((14, 9), 'right', '草莓种植圃', 'watering_plants'),
        'center_rug': ((9, 8), 'down', '庭院中央草坪', 'idle_down'),
        'door_mat': ((9, 5), 'down', '家门外', 'idle_down'),
    },
}

PORTAL_LAYOUTS = {
    'room_home_01': (
        ('portal_to_courtyard', (8, 11), 'courtyard_01', (9, 5), '推门去小庭院', (248, 320, 48, 64)),
        ('portal_to_2f', (13, 6), 'room_2f_01', (12, 6), '上二楼木梯', (448, 160, 32, 64)),
    ),
    'room_2f_01': (
        ('portal_to_1f', (13, 6), 'room_home_01', (12, 6), '下楼回一楼客厅', (448, 160, 32, 64)),
        ('portal_to_rooftop', (3, 9), 'rooftop_01', (11, 8), '爬木梯上屋顶', (64, 256, 32, 64)),
    ),
    'rooftop_01': (
        ('portal_to_2f', (12, 8), 'room_2f_01', (4, 9), '顺梯回二楼卧室', (416, 224, 32, 64)),
    ),
    'courtyard_01': (
        ('portal_to_room01', (9, 4), 'room_home_01', (8, 10), '推门回一楼客厅', (288, 92, 32, 68)),
    ),
}


def room_layers(rug_ids, upstairs):
    width, height = ROOM_SIZE
    floor = [[(x + y) % 2 for x in range(width)] for y in range(height)]
    walls = [[-1] * width for _ in range(height)]
    walls[0] = [10, *([40 if upstairs else 8] * 14), 23]
    walls[1] = [11, *([41 if upstairs else 9] * 14), 29]
    for y in range(2, height-1):
        walls[y][0], walls[y][-1] = 10, 23
    walls[-1] = [30, *([12] * 14), 31]
    for y, rug_row in enumerate(rug_ids, 5):
        floor[y][6:11] = rug_row
    if upstairs:
        for y in (0, 1):
            floor[y][5:9] = walls[y][5:9] = [-1] * 4
        walls[0][11] = 25
    else:
        for y in (0, 1):
            floor[y][6:10] = [-1] * 4
            walls[y][6:10] = list(range(32+y*4, 36+y*4))
        walls[0][5], walls[0][12] = 26, 24
        walls[-1][8] = 20
        floor[10][7:10] = [2, 21, 2]
    collision = [[int(y < 2 or tile not in (-1, 20)) for tile in row] for y, row in enumerate(walls)]
    return {'floor': floor, 'walls': walls}, collision


def roof_layers():
    width, height = ROOM_SIZE
    floor = [[-1 if y < 3 else 42 if 2 <= x <= 13 and y < 11 else 43
              for x in range(width)] for y in range(height)]
    walls = [[-1] * width for _ in range(height)]
    for y in range(3, 11):
        walls[y][1], walls[y][14] = 45, 46
    for x in range(2, 14):
        if x not in (4, 5, 6):
            walls[3][x] = 44
        walls[10][x] = 44
    collision = [[int(not (2 <= x <= 13 and 4 <= y <= 9)) for x in range(width)]
                 for y in range(height)]
    return {'floor': floor, 'walls': walls}, collision


def yard_layers():
    width, height = ZONE_SPECS['courtyard_01'][1]
    floor = [[(x+y) % 2 for x in range(width)] for y in range(height)]
    walls = [[-1] * width for _ in range(height)]
    floor[0] = [16] * width
    floor[1] = [20 if x in (2, 5, 15, 18) else 17 for x in range(width)]
    floor[2] = [18 + x % 2 for x in range(width)]
    for y in range(3, 14):
        walls[y][0] = walls[y][-1] = 7
    walls[14] = [6] * width
    for x, y in ((9, 5), (9, 6), (9, 7), (8, 7), (7, 7), (6, 7), (6, 8), (6, 9), (6, 10),
                 (5, 10), (4, 10), (3, 10), (6, 11), (6, 12), (6, 13), (7, 13), (8, 13), (9, 13),
                 (10, 13), (11, 13), (12, 13), (13, 13), (14, 13), (14, 12), (14, 11), (14, 10),
                 (14, 9), (14, 8), (14, 7), (13, 7), (12, 7), (11, 7), (10, 7)):
        floor[y][x] = 2 + (x+y) % 2
    floor[4][9] = 5
    floor[5][9] = 4
    for x, y, tile in ((1, 4, 8), (2, 5, 11), (4, 4, 9), (5, 6, 9), (1, 10, 10), (2, 11, 11),
                       (3, 12, 10), (5, 13, 9), (2, 13, 8), (13, 4, 21), (15, 3, 8), (16, 4, 10),
                       (17, 3, 9), (17, 5, 21), (15, 6, 10), (18, 7, 8), (18, 10, 9), (17, 11, 11),
                       (16, 12, 10), (18, 13, 8), (14, 5, 11), (2, 6, 12), (15, 10, 12)):
        floor[y][x] = tile
    collision = [[int(y < 3 or tile != -1) for tile in row] for y, row in enumerate(walls)]
    return {'floor': floor, 'walls': walls}, collision


def light(name, x, y, radius, color, *phases):
    return {'id': name, 'x': x, 'y': y, 'radius': radius, 'color': color, 'phases': list(phases)}


def base_zone(zone_id, assets, layers, collision):
    title, (width, height), spawn, _ = ZONE_SPECS[zone_id]
    return {
        'zone_id': zone_id, 'title': title, 'version': '4.0', 'tile_size': TILE_SIZE,
        'width_tiles': width, 'height_tiles': height, 'spawn_tile': list(spawn), 'assets': assets,
        'layers': layers, 'props': [], 'slots': {}, 'lights': [], 'cutouts': {}, 'npcs': {},
        'collision': collision,
        'anchors': {name: {'tile': list(tile), 'facing': facing, 'label': label, 'default_pose': pose}
                    for name, (tile, facing, label, pose) in ANCHOR_LAYOUTS[zone_id].items()},
        'portals': [{'portal_id': name, 'from_zone': zone_id, 'tile': list(tile),
                     'target_zone': target, 'target_tile': list(landing), 'label': label, 'unlocked': True,
                     'hit_rect_px': list(hit_rect)}
                    for name, tile, target, landing, label, hit_rect in PORTAL_LAYOUTS[zone_id]],
    }


def add_prop(zone, atlas, name, x, y, sort_y, *, source=None, anchor=None, clickable=True, **fields):
    anchor = anchor or name
    rectangle = atlas[source or name]
    zone['props'].append({'prop_id': name, 'anchor_id': anchor, 'label': zone['anchors'][anchor]['label'],
                          'src_rect': rectangle, 'dest_px': [x, y], 'sort_y': sort_y,
                          'clickable': clickable, **fields})
    if not fields.get('overlay'):
        _, _, width, height = rectangle
        for row in zone['collision'][y//TILE_SIZE:(y+height)//TILE_SIZE]:
            row[x//TILE_SIZE:(x+width)//TILE_SIZE] = [1] * (width//TILE_SIZE)


def cutout_rects(native_rects, left, top):
    return [[left+2*x, top+2*y, w*2, h*2] for x, y, w, h in native_rects]


def first_floor(assets, atlas, rug_ids):
    zone = base_zone('room_home_01', assets, *room_layers(rug_ids, upstairs=False))
    add_prop(zone, atlas, 'bookshelf', 32, 0, 94)
    add_prop(zone, atlas, 'window_nook', 224, 64, 94)
    add_prop(zone, atlas, 'wall_poster_slot', 320, 0, 30)
    add_prop(zone, atlas, 'tea_bar', 320, 32, 94)
    add_prop(zone, atlas, 'kitchen_oven', 416, 32, 94, source='kitchen_oven_idle',
             frames_rects=[atlas['kitchen_oven_idle'], atlas['kitchen_oven_baking']],
             frame_when='oven_baking')
    add_prop(zone, atlas, 'stairs_up', 448, 160, 220, clickable=False, portal_id='portal_to_2f')
    add_prop(zone, atlas, 'computer_desk', 64, 288, 350)
    add_prop(zone, atlas, 'art_easel', 352, 288, 350)
    zone['slots'] = {
        'wall_poster_slot': {'prop_id': 'wall_poster_slot', 'anchor_id': 'wall_poster_slot',
                             'dest_rect': [328, 10, 46, 14]},
        'easel_meme_slot': {'prop_id': 'art_easel', 'anchor_id': 'art_easel', 'dest_rect': [360, 306, 26, 20]},
        'desk_notebook_slot': {'prop_id': 'computer_desk', 'anchor_id': 'computer_desk',
                               'dest_rect': [126, 316, 14, 4]},
    }
    zone['lights'] = [light('window_light', 256, 42, 144, 'rgba(255, 231, 184, 0.38)', 'morning', 'afternoon', 'evening'),
                      light('desk_lamp', 146, 298, 96, 'rgba(255, 224, 160, 0.40)', 'evening', 'night'),
                      light('tea_lamp', 400, 14, 88, 'rgba(255, 220, 150, 0.35)', 'evening', 'night')]
    zone['cutouts']['window_panes'] = cutout_rects(WINDOW_GLASS, 192, 0)
    return zone


def second_floor(assets, atlas, rug_ids):
    zone = base_zone('room_2f_01', assets, *room_layers(rug_ids, upstairs=True))
    add_prop(zone, atlas, 'bed', 32, 32, 124)
    add_prop(zone, atlas, 'skylight_window', 160, 0, 62, anchor='skylight')
    add_prop(zone, atlas, 'skylight', 160, 64, 94)
    add_prop(zone, atlas, 'attic_corner', 352, 32, 94)
    add_prop(zone, atlas, 'stairs_down', 448, 160, 220, anchor='door_mat', clickable=False, portal_id='portal_to_1f')
    add_prop(zone, atlas, 'ladder_up', 64, 256, 316, clickable=False, portal_id='portal_to_rooftop')
    zone['lights'] = [light('night_lamp', 86, 50, 86, 'rgba(255, 215, 130, 0.45)', 'night', 'late_night'),
                      light('skylight', 223, 46, 116, 'rgba(180, 200, 255, 0.26)', 'night', 'late_night')]
    zone['cutouts']['skylight_panes'] = cutout_rects(SKYLIGHT_GLASS, 160, 0)
    return zone


def rooftop(assets, atlas):
    zone = base_zone('rooftop_01', assets, *roof_layers())
    add_prop(zone, atlas, 'roof_horizon', 0, 64, 96, anchor='center_rug', clickable=False)
    add_prop(zone, atlas, 'skylight_outer', 128, 96, 126, anchor='center_rug', clickable=False)
    for state, condition in (('empty', '!quilt_sunning'), ('full', 'quilt_sunning')):
        add_prop(zone, atlas, f'quilt_rack_{state}', 224, 160, 220, anchor='quilt_rack',
                 prop_group='quilt_rack', visible_when=condition)
    add_prop(zone, atlas, 'rooftop_bench', 96, 192, 252)
    add_prop(zone, atlas, 'ladder_down', 416, 224, 284, anchor='door_mat', clickable=False, portal_id='portal_to_2f')
    zone['cutouts']['sky_rect'] = [0, 0, 512, 96]
    return zone


def courtyard(assets, atlas, cat_poses):
    zone = base_zone('courtyard_01', assets, *yard_layers())
    zone['cutouts']['night_sky'] = [0, 0, zone['width_tiles'] * TILE_SIZE, 3 * TILE_SIZE]
    add_prop(zone, atlas, 'house_exterior', 192, 0, 126, anchor='door_mat', clickable=False)
    add_prop(zone, atlas, 'house_sign', 224, 128, 158)
    add_prop(zone, atlas, 'wind_chime', 352, 64, 126, source='wind_chime_left', overlay=True,
             parent_prop_id='house_exterior', frames_rects=[atlas['wind_chime_left'], atlas['wind_chime_right']])
    add_prop(zone, atlas, 'osmanthus_tree', 32, 64, 154)
    add_prop(zone, atlas, 'gazebo', 32, 192, 312)
    # The V4 draft's x=224 footprint covers the fixed house-sign anchor [8, 5].
    add_prop(zone, atlas, 'yard_tea_table', 192, 160, 218, visible_when='weather_sunny_day')
    add_prop(zone, atlas, 'strawberry_patch', 480, 256, 314, source='strawberry_patch_seed',
             stage_rects=[atlas[f'strawberry_patch_{stage}'] for stage in ('seed', 'flower', 'ripe')])
    zone['cutouts']['night_windows'] = cutout_rects(facade_glass(), 192, 0)
    zone['lights'] = [light('warm_house', 300, 116, 132, 'rgba(255, 209, 124, 0.32)',
                            'evening', 'night', 'late_night')]
    zone['npcs']['cat'] = {'sprite': f'/ui/{CAT_FILE}', 'frame_size': [32, 32], 'anchor_px': [16, 26],
                           'default_tile': [10, 10],
                           'roam_bounds': {'x_min': 7, 'x_max': 12, 'y_min': 8, 'y_max': 12},
                           'poses': cat_poses}
    return zone


def image_asset(url, images):
    name = url.removeprefix('/ui/')
    if url != '/ui/' + name or name not in images:
        raise ValueError(f'Unknown image asset: {url}')
    return images[name]


def rect_inside(inner, outer):
    x, y, w, h = inner
    left, top, width, height = outer
    return left <= x < x+w <= left+width and top <= y < y+h <= top+height


def rects_overlap(first, second):
    x, y, w, h = first
    left, top, width, height = second
    return x < left+width and left < x+w and y < top+height and top < y+h


def source_slice(atlas, rect):
    x, y, w, h = rect
    if not rect_inside(rect, (0, 0, *atlas.size)):
        raise ValueError(f'Atlas slice outside {atlas.size}: {rect}')
    return atlas.crop((x, y, x+w, y+h))


def reachable_tiles(collision, spawn):
    free = {(x, y) for y, row in enumerate(collision) for x, value in enumerate(row) if value == 0}
    if spawn not in free:
        raise ValueError(f'Blocked spawn: {spawn}')
    walkable = {spawn}
    queue = deque([spawn])
    while queue:
        x, y = queue.popleft()
        for cell in ((x-1, y), (x+1, y), (x, y-1), (x, y+1)):
            if cell in free and cell not in walkable:
                walkable.add(cell)
                queue.append(cell)
    if walkable != free:
        raise ValueError(f'Disconnected walkable cells: {sorted(free - walkable)}')
    return walkable


def validate_poses(atlas, size, poses):
    w, h = size
    for name, pose in poses.items():
        if len(set(pose['cols'])) < 2 or pose['fps'] <= 0:
            raise ValueError(f'Pose must have a multi-frame loop: {name}')
        for column in pose['cols']:
            if source_slice(atlas, (w*column, h*pose['row'], w, h)).getbbox() is None:
                raise ValueError(f'Empty frame for {name}: {pose["row"]}/{column}')


def validate_appended_frames(atlas, poses):
    w, h = FRAME_SIZE
    first_run_row = max(row for _, row, _, _, _ in V5_ANIMATIONS) + 1
    motion = [(f'run_{direction}', row, range(4), 10)
              for row, direction in enumerate(RUN_DIRECTIONS, first_run_row)]
    for name, row, cols, fps in [*(spec[:4] for spec in V5_ANIMATIONS), *motion]:
        if poses.get(name) != {'row': row, 'cols': list(cols), 'fps': fps}:
            raise ValueError(f'Incorrect frame mapping: {name}')
        frames = [source_slice(atlas, (w*col, h*row, w, h)) for col in cols]
        if len({frame.tobytes() for frame in frames}) != len(cols):
            raise ValueError(f'Duplicate frames in loop: {name}')
        for frame in frames:
            x, y, right, bottom = frame.getbbox()
            if x < 1 or y < 1 or right >= w or bottom > FRAME_FOOT[1]:
                raise ValueError(f'Frame touches a cell edge or extends below the foot anchor: {name}')


def validate_portal_hits(zone, bounds):
    hits = {}
    for portal in zone['portals']:
        name = portal['portal_id']
        rect = portal.get('hit_rect_px')
        if not rect or not rect_inside(rect, bounds) or any(rects_overlap(rect, hit) for hit in hits.values()):
            raise ValueError(f'Missing, out-of-bounds or overlapping portal hit area: {name}')
        hits[name] = rect

    ladder_portals = set()
    for prop in zone['props']:
        rect = [*prop['dest_px'], *prop['src_rect'][2:]]
        name = prop['prop_id']
        portal_id = prop.get('portal_id')
        if portal_id:
            if portal_id in ladder_portals or prop['clickable'] or hits.get(portal_id) != rect:
                raise ValueError(f'Portal must be the sole hotspot and match its ladder geometry: {name}')
            ladder_portals.add(portal_id)
        if prop['clickable'] and any(rects_overlap(rect, hit) for hit in hits.values()):
            raise ValueError(f'Clickable prop overlaps a portal: {name}')

    # Doors have no prop of their own: both the threshold and approach must hit.
    for portal_id, tiles in (
        ('portal_to_courtyard', ((8, 10), (8, 11))),
        ('portal_to_room01', ((9, 3), (9, 4))),
    ):
        if portal_id in hits and any(
                not rect_inside((x*TILE_SIZE, y*TILE_SIZE, TILE_SIZE, TILE_SIZE), hits[portal_id])
                for x, y in tiles):
            raise ValueError(f'Door hotspot misses the door or doorstep: {portal_id}')


def validate_props(zone, atlas, bounds):
    props = zone['props']
    by_id = {prop['prop_id']: prop for prop in props}
    if len(by_id) != len(props):
        raise ValueError('Duplicate prop IDs')
    occupied = {}
    groups = {}
    dest_rects = {}
    for prop in props:
        name = prop['prop_id']
        w, h = prop['src_rect'][2:]
        x, y = prop['dest_px']
        target = dest_rects[name] = [x, y, w, h]
        if (not rect_inside(target, bounds) or any(value % TILE_SIZE for value in target)
                or prop['anchor_id'] not in zone['anchors']):
            raise ValueError(f'Invalid prop placement or anchor: {name}')
        frames = prop.get('frames_rects', [])
        stages = prop.get('stage_rects', [])
        for rect in (prop['src_rect'], *frames, *stages):
            if rect[2:] != [w, h] or any(value % TILE_SIZE for value in rect):
                raise ValueError(f'Invalid source alignment or frame size: {name} {rect}')
            if source_slice(atlas, rect).getbbox() is None:
                raise ValueError(f'Empty prop frame: {name} {rect}')
        if ((frames and (len(frames) != 2 or frames[0] != prop['src_rect']))
                or (stages and (len(stages) != 3 or stages[0] != prop['src_rect']))):
            raise ValueError(f'Invalid default frame or number of variants: {name}')
        if 'frame_when' in prop and (prop['frame_when'] != 'oven_baking' or not frames):
            raise ValueError(f'Invalid frame condition: {name}')
        if prop.get('visible_when') not in (None, 'quilt_sunning', '!quilt_sunning', 'weather_sunny_day'):
            raise ValueError(f'Unknown prop condition: {name}')
        if prop.get('overlay'):
            continue
        if not y <= prop['sort_y'] <= y+h:
            raise ValueError(f'Depth baseline outside prop: {name}')
        group = prop.get('prop_group')
        if group:
            groups.setdefault(group, []).append(prop)
        for row in range(y//TILE_SIZE, (y+h)//TILE_SIZE):
            for col in range(x//TILE_SIZE, (x+w)//TILE_SIZE):
                cell = col, row
                if zone['collision'][row][col] != 1:
                    raise ValueError(f'Prop occupies a walkable cell: {name} {cell}')
                if cell in occupied and (not group or occupied[cell].get('prop_group') != group):
                    raise ValueError(f'Overlapping props: {occupied[cell]["prop_id"]} and {name} at {cell}')
                occupied[cell] = prop
    for group, variants in groups.items():
        placements = {(tuple(dest_rects[prop['prop_id']]), prop['anchor_id'], prop['sort_y']) for prop in variants}
        conditions = {prop.get('visible_when') for prop in variants}
        if (len(placements) != 1 or len(variants) != 2 or
                len(conditions) != 2 or not any(flag and '!' + flag in conditions for flag in conditions)):
            raise ValueError(f'Invalid shared footprint or visibility in group {group}')
    for prop in props:
        if not prop.get('overlay'):
            continue
        name, parent = prop['prop_id'], prop.get('parent_prop_id')
        if (not parent or parent not in by_id or by_id[parent].get('overlay')
                or prop['sort_y'] != by_id[parent]['sort_y']
                or not rect_inside(dest_rects[name], dest_rects[parent])):
            raise ValueError(f'Overlay is outside its parent or uses a different depth: {name}')
    for name, slot in zone['slots'].items():
        parent = slot['prop_id']
        if (parent not in by_id or slot['anchor_id'] != by_id[parent]['anchor_id']
                or not rect_inside(slot['dest_rect'], dest_rects[parent])):
            raise ValueError(f'Invalid content slot: {name}')


def validate_map(zone, images):
    width, height = zone['width_tiles'], zone['height_tiles']
    bounds = (0, 0, width*TILE_SIZE, height*TILE_SIZE)
    assets = zone['assets']
    floor, walls = zone['layers']['floor'], zone['layers']['walls']
    collision = zone['collision']
    for matrix in (floor, walls, collision):
        if len(matrix) != height or any(len(row) != width for row in matrix):
            raise ValueError('Map matrix dimensions do not match metadata')
    if any(value not in (0, 1) for row in collision for value in row):
        raise ValueError('Collision values must be 0 or 1')
    walkable = reachable_tiles(collision, tuple(zone['spawn_tile']))
    for name, anchor in zone['anchors'].items():
        if tuple(anchor['tile']) not in walkable or anchor['default_pose'] not in assets['character_poses']:
            raise ValueError(f'Unreachable anchor or missing pose: {name}')
    portal_ids = set()
    for portal in zone['portals']:
        name = portal['portal_id']
        if (tuple(portal['tile']) not in walkable or portal['from_zone'] != zone['zone_id']
                or not portal['unlocked'] or name in portal_ids):
            raise ValueError(f'Invalid or unreachable portal: {name}')
        portal_ids.add(name)

    tileset = image_asset(assets['tileset'], images)
    props = image_asset(assets['props'], images)
    tile_cols = assets['tileset_cols']
    scene = Pixels(bounds[2:])
    for layer in (floor, walls):
        for y, row in enumerate(layer):
            for x, index in enumerate(row):
                if index == -1:
                    continue
                tile = source_slice(tileset, (index%tile_cols*TILE_SIZE, index//tile_cols*TILE_SIZE,
                                              TILE_SIZE, TILE_SIZE))
                if tile.getbbox() is None:
                    raise ValueError(f'Empty tile index {index} at {(x, y)}')
                scene.paste(tile, x*TILE_SIZE, y*TILE_SIZE)
    validate_props(zone, props, bounds)
    validate_portal_hits(zone, bounds)
    if zone['zone_id'] == 'room_2f_01':
        skylight_props = {prop['prop_id']: prop for prop in zone['props']}
        for name in ('skylight_window', 'skylight'):
            prop = skylight_props.get(name, {})
            if not prop.get('clickable') or prop.get('anchor_id') != 'skylight':
                raise ValueError(f'Skylight glass and mat must both resolve to the skylight activity: {name}')
    for prop in sorted(zone['props'], key=lambda item: item['sort_y']):
        scene.paste(source_slice(props, prop['src_rect']), *prop['dest_px'])
    for key, value in zone['cutouts'].items():
        for rect in (value,) if key in ('sky_rect', 'night_sky') else value:
            if not rect_inside(rect, bounds):
                raise ValueError(f'Weather cutout is outside the map: {key} {rect}')
            alpha = source_slice(scene.image, rect).getchannel('A').getextrema()
            if key in ('window_panes', 'skylight_panes') and alpha != (0, 0):
                raise ValueError(f'Blocked transparent window: {key} {rect}')
            if key == 'night_windows' and alpha != (255, 255):
                raise ValueError(f'Missing painted glass for the night overlay: {rect}')
    if 'night_sky' in zone['cutouts']:
        _, _, w, h = zone['cutouts']['night_sky']
        sky = image_asset(assets['night_sky'], images)
        if sky.size != (w, 2 * h) or sky.getchannel('A').getextrema() != (255, 255):
            raise ValueError('The two night backgrounds must cover the entire sky cutout')
    for name, npc in zone['npcs'].items():
        box = npc['roam_bounds']
        roaming = {(x, y) for y in range(box['y_min'], box['y_max']+1)
                   for x in range(box['x_min'], box['x_max']+1)}
        if (not roaming <= walkable or tuple(npc['default_tile']) not in roaming
                or any(floor[y][x] not in (0, 1) for x, y in roaming)):
            raise ValueError(f'Roaming area is blocked or lacks clear grass: {name}')
        validate_poses(image_asset(npc['sprite'], images), npc['frame_size'], npc['poses'])
    return walkable


def validate_world(zones, images, poses, icons):
    validate_poses(images[CHARACTER_FILE], FRAME_SIZE, poses)
    validate_appended_frames(images[CHARACTER_FILE], poses)
    for cell in icons.values():
        if source_slice(images[ICONS_FILE], (cell['col']*24, cell['row']*24, 24, 24)).getbbox() is None:
            raise ValueError(f'Empty icon: {cell}')
    reached = {}
    for zone_id, zone in zones.items():
        try:
            if zone['assets']['character_poses'] != poses:
                raise ValueError('Character animation map does not match the shared sheet')
            reached[zone_id] = validate_map(zone, images)
        except ValueError as error:
            raise ValueError(f'{zone_id}: {error}') from error
    for zone_id, zone in zones.items():
        for portal in zone['portals']:
            target = portal['target_zone']
            if (target not in reached or tuple(portal['target_tile']) not in reached[target]
                    or not any(other['target_zone'] == zone_id for other in zones[target]['portals'])):
                raise ValueError(f'Invalid landing or missing return from {zone_id}: {portal["portal_id"]}')
        print(f'Validated {zone_id}: {len(reached[zone_id])} connected tiles, '
              f'{len(zone["anchors"])} anchors, {len(zone["portals"])} portals')


def main():
    room_tiles, rug_ids = build_tileset()
    room_props, room_atlas = build_props()
    yard_props, yard_atlas = build_yard_props()
    character, poses = build_character()
    icons, icon_cells = build_icons()
    cat, cat_poses = build_cat_sheet()
    sky_width = ZONE_SPECS['courtyard_01'][1][0] * TILE_SIZE
    images = {ROOM_TILES: room_tiles, ROOM_PROPS: room_props, YARD_TILES: build_yard_tiles(),
              YARD_PROPS: yard_props, CHARACTER_FILE: character, ICONS_FILE: icons, CAT_FILE: cat,
              YARD_NIGHT: build_yard_night_sky(sky_width, 3 * TILE_SIZE), MOON_SHEET: build_moon_sheet()}

    assets = {'tileset_cols': 8, 'character': f'/ui/{CHARACTER_FILE}',
              'character_frame_size': list(FRAME_SIZE), 'character_anchor_px': list(FRAME_FOOT),
              'tile_foot_px': list(TILE_FOOT), 'character_poses': poses,
              'icons': f'/ui/{ICONS_FILE}', 'icon_frame_size': [24, 24], 'icon_cells': icon_cells}
    interior = dict(assets, tileset=f'/ui/{ROOM_TILES}', props=f'/ui/{ROOM_PROPS}')
    exterior = dict(assets, tileset=f'/ui/{YARD_TILES}', props=f'/ui/{YARD_PROPS}',
                    night_sky=f'/ui/{YARD_NIGHT}')
    zones = {room['zone_id']: room for room in (
        first_floor(interior, room_atlas, rug_ids), second_floor(interior, room_atlas, rug_ids),
        rooftop(interior, room_atlas), courtyard(exterior, yard_atlas, cat_poses),
    )}
    for zone_id in ('room_2f_01', 'rooftop_01', 'courtyard_01'):
        zone = zones[zone_id]
        zone['assets'] = dict(zone['assets'], moon={'sprite': f'/ui/{MOON_SHEET}',
                             'frame_size': MOON_FRAME, 'cols': MOON_COLS})
    validate_world(zones, images, poses, icon_cells)

    maps = {ZONE_SPECS[zone_id][3]: zone for zone_id, zone in zones.items()}
    for name in (*images, *maps):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', name) or '..' in name:
            raise ValueError(f'Invalid flat static asset path: {name}')
    destination = ROOT / 'web'
    destination.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix='.world-assets-', dir=ROOT) as staging:
        staging_dir = Path(staging)
        for name, image in images.items():
            image.save(staging_dir / name, format='PNG', compress_level=9)
        for name, zone in maps.items():
            (staging_dir / name).write_text(json.dumps(zone, ensure_ascii=False, indent=2) + '\n',
                                            encoding='utf-8', newline='\n')
        for name in (*images, *maps):
            generated = staging_dir / name
            current = destination / name
            if current.is_file() and current.read_bytes() == generated.read_bytes():
                continue
            generated.replace(current)
            print(f'Generated web/{name}')


if __name__ == '__main__':
    main()


