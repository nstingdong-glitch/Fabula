"""Clean AI-generated pixel art into strict pixel-grid frames and sprite sheets.

The tool removes a chroma-key background (green by default) with spill removal,
crops the opaque bounds, resizes with nearest-neighbour sampling, quantizes to
the Xingtang palette and writes both individual frames and a sheet with a frame
coordinate JSON.  It never touches the source files.
"""
import argparse
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

try:
    from PIL import Image
    import numpy as np
except ModuleNotFoundError as error:
    runtime = ROOT / 'runtime' / 'python.exe'
    if (error.name not in ('PIL', 'numpy') or __name__ != '__main__'
            or not runtime.is_file() or Path(sys.executable).resolve() == runtime.resolve()):
        raise
    import subprocess
    raise SystemExit(subprocess.call([str(runtime), str(Path(__file__).resolve()), *sys.argv[1:]]))

KIND_SIZES = {'character': 48, 'icon': 24, 'tile': 32}
PALETTE_XINGTANG = (
    '#4A3123', '#75492F', '#A96D43', '#DDA26B', '#FFF3D1', '#FFF9F0',
    '#FFE066', '#F6A6B2', '#8ECAE6', '#658659', '#A4B875', '#E8A44C',
    '#D99D62', '#B87970', '#6C9294', '#FFFFFF',
)
SUPPORTED = ('.png', '.jpg', '.jpeg', '.webp')


class CleanError(ValueError):
    pass


def parse_color(value):
    text = str(value or '').strip().lstrip('#')
    if len(text) == 3:
        text = ''.join(ch * 2 for ch in text)
    if not re.fullmatch(r'[0-9a-fA-F]{6}', text):
        raise CleanError(f'颜色格式无效：{value}')
    return tuple(int(text[index:index + 2], 16) for index in (0, 2, 4))


def hex_palette(values):
    return np.array([parse_color(item) for item in values], dtype=np.int32)


def remove_chroma(image, key=(0, 255, 0), tolerance=36, spill=True):
    """Return RGBA with the key background transparent and green fringes reduced."""
    array = np.asarray(image.convert('RGBA')).astype(np.int16)
    key_array = np.array(key, dtype=np.int32)
    distance = np.sqrt(((array[..., :3].astype(np.int32) - key_array) ** 2).sum(axis=-1))
    keyed = distance <= max(0, int(tolerance))
    array[keyed, 3] = 0
    if spill:
        fringe = (distance <= max(1, int(tolerance)) * 1.8) & ~keyed
        green = array[..., 1]
        other = np.maximum(array[..., 0], array[..., 2])
        array[..., 1] = np.where(fringe & (green > other), other, green)
    return Image.fromarray(np.clip(array, 0, 255).astype(np.uint8), 'RGBA')


def binary_alpha(image, threshold=128):
    array = np.asarray(image.convert('RGBA')).copy()
    array[..., 3] = np.where(array[..., 3] >= threshold, 255, 0)
    array[array[..., 3] == 0] = 0
    return Image.fromarray(array, 'RGBA')


def quantize_palette(image, palette=None):
    palette = palette if palette is not None else hex_palette(PALETTE_XINGTANG)
    palette = np.asarray(palette, dtype=np.int32)
    array = np.asarray(image.convert('RGBA')).astype(np.int16)
    mask = array[..., 3] > 0
    if not mask.any():
        return image
    pixels = array[mask][:, :3].astype(np.int32)
    distance = ((pixels[:, None, :] - palette[None, :, :]) ** 2).sum(axis=-1)
    nearest = palette[distance.argmin(axis=1)]
    array[mask, :3] = nearest
    return Image.fromarray(np.clip(array, 0, 255).astype(np.uint8), 'RGBA')


def to_grid(image, width, height=None):
    """Crop to opaque bounds, then nearest-scale and bottom-centre into width×height."""
    width = int(width)
    height = int(height or width)
    bbox = image.getbbox()
    if not bbox:
        raise CleanError('图片透明后没有可见像素。')
    cropped = image.crop(bbox)
    source_w, source_h = cropped.size
    scale = min(width / source_w, height / source_h)
    new_size = (max(1, round(source_w * scale)), max(1, round(source_h * scale)))
    scaled = cropped.resize(new_size, Image.NEAREST)
    canvas = Image.new('RGBA', (width, height), (0, 0, 0, 0))
    canvas.paste(scaled, ((width - new_size[0]) // 2, height - new_size[1]), scaled)
    return canvas


def clean_image(image, *, size=None, width=None, height=None, key=(0, 255, 0),
                tolerance=36, spill=True, palette=True, alpha_threshold=128):
    width = int(width or size or KIND_SIZES['character'])
    height = int(height or width)
    image = remove_chroma(image, key=key, tolerance=tolerance, spill=spill)
    image = binary_alpha(image, alpha_threshold)
    image = to_grid(image, width, height)
    if palette:
        image = quantize_palette(image)
    return image


def collect_files(source):
    source = Path(source)
    if source.is_file():
        return [source]
    if not source.is_dir():
        raise CleanError(f'输入路径不存在：{source}')
    files = [path for path in sorted(source.iterdir())
             if path.is_file() and path.suffix.lower() in SUPPORTED]
    if not files:
        raise CleanError('输入目录里没有可处理的图片。')
    return files


def build_sheet(frames, *, size, height=None, columns=4):
    width = int(size)
    height = int(height or width)
    columns = max(1, min(int(columns), 16))
    rows = max(1, math.ceil(len(frames) / columns))
    sheet = Image.new('RGBA', (columns * width, rows * height), (0, 0, 0, 0))
    meta = []
    for index, (name, image) in enumerate(frames):
        row, col = divmod(index, columns)
        x, y = col * width, row * height
        sheet.paste(image, (x, y), image)
        meta.append(dict(name=name, index=index, row=row, col=col,
                         x=x, y=y, width=width, height=height))
    return sheet, dict(frame_size=[width, height], columns=columns, rows=rows,
                       count=len(meta), frames=meta)


def run(source, destination, *, kind='character', size=None, height=None, key='#00FF00',
        tolerance=36, spill=True, palette=True, columns=4, stem='clean-sheet'):
    width = int(size or KIND_SIZES.get(kind, 48))
    height = int(height or width)
    if width < 8 or width > 512 or height < 8 or height > 512:
        raise CleanError('目标尺寸需要在 8 到 512 之间。')
    files = collect_files(source)
    destination = Path(destination)
    frames_dir = destination / 'frames'
    frames_dir.mkdir(parents=True, exist_ok=True)
    cleaned = []
    for path in files:
        with Image.open(path) as opened:
            image = clean_image(opened, width=width, height=height, key=parse_color(key),
                                tolerance=tolerance, spill=spill, palette=palette)
        out = frames_dir / (path.stem + '.png')
        image.save(out, format='PNG')
        cleaned.append((path.stem, image))
    sheet, meta = build_sheet(cleaned, size=width, height=height, columns=columns)
    sheet_path = destination / f'{stem}.png'
    meta_path = destination / f'{stem}.json'
    sheet.save(sheet_path, format='PNG', compress_level=9)
    meta.update(source=str(source), sheet=sheet_path.name,
                frames_dir=str(frames_dir.relative_to(destination)))
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n',
                         encoding='utf-8')
    return dict(ok=True, frames=len(cleaned), sheet=str(sheet_path),
                json=str(meta_path), size=width, height=height, columns=columns)


def main(argv=None):
    parser = argparse.ArgumentParser(description='清洗 AI 像素图并合成精灵表')
    parser.add_argument('--input', required=True, help='原图文件或目录')
    parser.add_argument('--output', default=str(ROOT / 'web' / 'world-clean'),
                        help='输出目录')
    parser.add_argument('--kind', default='character', choices=sorted(KIND_SIZES))
    parser.add_argument('--size', type=int, default=0, help='覆盖目标像素尺寸（方形）')
    parser.add_argument('--height', type=int, default=0, help='非方形帧的目标高度，可配合 --size 作为宽度')
    parser.add_argument('--key', default='#00FF00', help='色键背景颜色')
    parser.add_argument('--tolerance', type=int, default=36, help='色键容差')
    parser.add_argument('--columns', type=int, default=4, help='精灵表列数')
    parser.add_argument('--stem', default='clean-sheet', help='输出文件名前缀')
    parser.add_argument('--no-spill', action='store_true', help='关闭绿边清理')
    parser.add_argument('--no-palette', action='store_true', help='关闭调色板量化')
    args = parser.parse_args(argv)
    try:
        result = run(args.input, args.output, kind=args.kind,
                     size=args.size or None, height=args.height or None,
                     key=args.key, tolerance=args.tolerance,
                     spill=not args.no_spill, palette=not args.no_palette,
                     columns=args.columns, stem=args.stem)
    except (CleanError, OSError) as exc:
        print(f'clean_world_sprites failed: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
