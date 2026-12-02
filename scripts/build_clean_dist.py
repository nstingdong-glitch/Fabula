"""用白名单方式生成干净的可运行分发包。

用法：
    python scripts/build_clean_dist.py

输出：
    dist/Fabula/  （每次运行都会先清空重来）

只拷贝运行必需的文件；个人数据、密钥、缓存、测试与历史构建不会进入
输出目录。product-build.json 会被重写，凡是含本机绝对路径的字段一律剥离。
"""
import json
import os
from pathlib import Path
import re
import shutil

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'dist' / 'Fabula'

# 运行必需的单个文件。
FILES = (
    'Fabula.exe',
    'Fabula.exe.config',
    'WebView2Loader.dll',
    'app.py',
    'desktop/serve.py',
    'desktop/diagnose.py',
)

# 运行必需的目录（按白名单整体拷贝，内部再做排除）。
TREES = (
    'chatlocal',
    'controller',
    'web',
    'runtime',
    'components/snowluma',
    # Fabula.exe.config 的 probing privatePath 指向 _internal，
    # 桌面壳启动时需要从这里加载 WebView2 / QQ 锁等程序集。
    '_internal',
)

# 任何层级都跳过的目录与文件。
SKIP_DIRS = {'__pycache__', '.cache', '.tmp', 'tests', '.git'}
SKIP_FILE_NAMES = {'.env'}
SKIP_FILE_SUFFIXES = ('.pyc', '.pyo')

# components/snowluma 专属排除。
SNOWLUMA = Path('components/snowluma')
SNOWLUMA_SKIP_TOP_DIRS = {'logs'}
SNOWLUMA_SKIP_CONFIG_NAMES = {'tulpa-owner.json', 'webui.json'}
SNOWLUMA_SKIP_CONFIG_PATTERN = re.compile(r'onebot_.*\.json', re.I)

# 匹配本机绝对路径：盘符路径（D:\...）或 UNC 路径（\\server\share）。
LOCAL_ABSOLUTE_PATH = re.compile(
    r"""(?i)(?:^|[\s"'=(:,\[])(?:[a-z]:[\\/]|\\\\[^\\/\s]+[\\/])""")


def _is_link(path):
    return path.is_symlink() or (hasattr(os.path, 'isjunction') and os.path.isjunction(path))


def _copy_file(relative, stats):
    source = ROOT / relative
    if not source.is_file():
        raise SystemExit(f'缺少必需文件：{relative}')
    target = OUT / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    stats['files'] += 1
    stats['bytes'] += source.stat().st_size


def _copy_tree(relative, stats):
    source = ROOT / relative
    if not source.is_dir():
        raise SystemExit(f'缺少必需目录：{relative}')
    snowluma = Path(relative) == SNOWLUMA
    target = OUT / relative
    print(f'  拷贝 {relative}/ ...')
    for base, dirs, files in os.walk(source):
        base_path = Path(base)
        current = base_path.relative_to(source)
        kept = []
        for name in dirs:
            child = base_path / name
            if _is_link(child) or name in SKIP_DIRS:
                stats['skipped'] += 1
                continue
            if snowluma:
                if current == Path('.') and name in SNOWLUMA_SKIP_TOP_DIRS:
                    stats['skipped'] += 1
                    continue
                if current == Path('data') and name.isdigit():
                    stats['skipped'] += 1
                    continue
            kept.append(name)
        dirs[:] = kept

        destination = target / current
        destination.mkdir(parents=True, exist_ok=True)
        for name in files:
            path = base_path / name
            if _is_link(path) or name in SKIP_FILE_NAMES or name.endswith(SKIP_FILE_SUFFIXES):
                stats['skipped'] += 1
                continue
            if snowluma and current == Path('config'):
                if name in SNOWLUMA_SKIP_CONFIG_NAMES or SNOWLUMA_SKIP_CONFIG_PATTERN.fullmatch(name):
                    stats['skipped'] += 1
                    continue
            shutil.copy2(path, destination / name)
            stats['files'] += 1
            stats['bytes'] += path.stat().st_size


def _strip_local_paths(value, counter):
    """递归删除值为本机绝对路径的字段（字典键或列表项）。"""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if isinstance(item, str) and LOCAL_ABSOLUTE_PATH.search(item):
                counter[0] += 1
                continue
            result[key] = _strip_local_paths(item, counter)
        return result
    if isinstance(value, list):
        result = []
        for item in value:
            if isinstance(item, str) and LOCAL_ABSOLUTE_PATH.search(item):
                counter[0] += 1
                continue
            result.append(_strip_local_paths(item, counter))
        return result
    return value


def _copy_product_build(stats):
    source = ROOT / 'product-build.json'
    if not source.is_file():
        print('product-build.json 未找到，跳过。')
        return
    try:
        value = json.loads(source.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        raise SystemExit(f'product-build.json 无法解析，已停止：{exc}')
    counter = [0]
    cleaned = _strip_local_paths(value, counter)
    target = OUT / 'product-build.json'
    target.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    stats['files'] += 1
    stats['bytes'] += target.stat().st_size
    print(f'  product-build.json：已剥离 {counter[0]} 个含本机绝对路径的字段。')


def main():
    print(f'项目根目录：{ROOT}')
    print(f'输出目录：  {OUT}')
    if OUT.exists():
        print('清理旧输出 ...')
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)

    stats = {'files': 0, 'bytes': 0, 'skipped': 0}
    for relative in FILES:
        _copy_file(relative, stats)
    for relative in TREES:
        _copy_tree(relative, stats)
    _copy_product_build(stats)

    size_mb = stats['bytes'] / (1024 * 1024)
    print('完成。')
    print(f'  文件数：{stats["files"]}')
    print(f'  体积：  {size_mb:.1f} MB')
    print(f'  已跳过：{stats["skipped"]} 个目录/文件（缓存、测试、个人数据等）')
    print('已排除：.env、data/、.tmp/、.cache/、__pycache__/、tests/、legacy/、'
          'releases/、desktop/native/、snowluma 的配置凭据与 QQ 数据/日志。')


if __name__ == '__main__':
    main()
