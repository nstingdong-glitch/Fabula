"""Generate ten gentle 8-bit style sound effects with the standard library.

22050 Hz, 16-bit PCM mono, short ADSR envelopes and a final fade so nothing
clicks.  Files are written into web/ and stay below the 40 KB budget.
"""
import argparse
import math
import random
import struct
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RATE = 22050
MAX_BYTES = 40 * 1024
FILES = ('world-sfx-pat.wav', 'world-sfx-eat.wav', 'world-sfx-note.wav',
         'world-sfx-chime.wav', 'world-sfx-door.wav',
         'world-sfx-windchime.wav', 'world-sfx-meow.wav', 'world-sfx-oven.wav',
         'world-sfx-water.wav', 'world-sfx-stairs.wav',
         'world-sfx-music.wav', 'world-sfx-gacha.wav', 'world-sfx-switch.wav')


def _adsr(length, *, attack=.008, decay=.05, sustain=.55, release=.12):
    attack_n = max(1, int(attack * RATE))
    decay_n = max(1, int(decay * RATE))
    release_n = max(1, int(release * RATE))
    sustain_n = max(0, length - attack_n - decay_n - release_n)
    values = []
    for index in range(length):
        if index < attack_n:
            value = index / attack_n
        elif index < attack_n + decay_n:
            value = 1.0 - (1.0 - sustain) * (index - attack_n) / decay_n
        elif index < attack_n + decay_n + sustain_n:
            value = sustain
        else:
            remain = length - index
            value = sustain * max(0.0, remain / release_n)
        values.append(value)
    return values


def _triangle(phase):
    return 2.0 * abs(2.0 * (phase - math.floor(phase + .5))) - 1.0


def _tone(freq, seconds, *, volume=.35, wave='sine', decay=.0):
    length = max(1, int(seconds * RATE))
    envelope = _adsr(length)
    step = 2.0 * math.pi * float(freq) / RATE
    samples = []
    for index in range(length):
        phase = step * index
        value = math.sin(phase) if wave == 'sine' else _triangle(phase / (2 * math.pi))
        if decay:
            value *= math.exp(-index / (RATE * decay))
        samples.append(value * envelope[index] * volume)
    return samples


def _mix(base, extra, offset=0):
    needed = offset + len(extra)
    if len(base) < needed:
        base.extend([0.0] * (needed - len(base)))
    for index, value in enumerate(extra):
        base[offset + index] += value
    return base


def _noise(seconds, *, volume=.16, smooth=8, seed=7):
    rng = random.Random(seed)
    length = max(1, int(seconds * RATE))
    raw = [rng.uniform(-1.0, 1.0) for _ in range(length + smooth)]
    smooth_values = []
    running = 0.0
    for index, value in enumerate(raw):
        running += value
        if index >= smooth:
            running -= raw[index - smooth]
        smooth_values.append(running / smooth)
    envelope = _adsr(length, attack=.004, decay=.03, sustain=.45, release=.18)
    return [smooth_values[index] * envelope[index] * volume for index in range(length)]


def _bell(freq, seconds, *, volume=.25, decay=.22):
    return _tone(freq, seconds, volume=volume, wave='sine', decay=decay)


def _silence(seconds):
    return [0.0] * max(0, int(seconds * RATE))


def _finish(samples, peak=.78):
    # 5 ms fade at both ends and a conservative peak limit.
    fade = max(1, int(.005 * RATE))
    for index in range(min(fade, len(samples))):
        samples[index] *= index / fade
    for index in range(min(fade, len(samples))):
        samples[-1 - index] *= index / fade
    maximum = max((abs(value) for value in samples), default=0.0)
    scale = peak / maximum if maximum > peak else 1.0
    return [max(-1.0, min(1.0, value * scale)) for value in samples]


def build_pat():
    samples = _tone(660, .16, volume=.32, wave='triangle', decay=.18)
    _mix(samples, _tone(880, .20, volume=.30, wave='triangle', decay=.16),
         offset=int(.13 * RATE))
    _mix(samples, _silence(.02))
    return _finish(samples)


def build_eat():
    samples = []
    for index, freq in enumerate((523.25, 659.25, 783.99)):
        note = _tone(freq, .13, volume=.28, wave='triangle', decay=.16)
        _mix(samples, note, offset=int(index * .09 * RATE))
    _mix(samples, _silence(.03))
    return _finish(samples)


def build_note():
    samples = _noise(.16, volume=.14, seed=17)
    _mix(samples, _bell(1046.5, .34, volume=.22, decay=.20), offset=int(.045 * RATE))
    _mix(samples, _bell(1318.5, .28, volume=.16, decay=.18), offset=int(.12 * RATE))
    _mix(samples, _silence(.02))
    return _finish(samples)


def build_chime():
    samples = _bell(880, .42, volume=.24, decay=.26)
    _mix(samples, _bell(1174.7, .40, volume=.20, decay=.24), offset=int(.16 * RATE))
    _mix(samples, _bell(1568.0, .30, volume=.12, decay=.20), offset=int(.30 * RATE))
    _mix(samples, _silence(.03))
    return _finish(samples)


def build_door():
    samples = []
    for index in range(2):
        knock = _tone(104, .16, volume=.42, wave='sine', decay=.07)
        _mix(knock, _noise(.12, volume=.10, seed=31 + index))
        _mix(samples, knock, offset=int(index * .19 * RATE))
    _mix(samples, _silence(.04))
    return _finish(samples, peak=.72)


def _sweep(start_freq, mid_freq, end_freq, seconds, *, volume=.25, wave='triangle'):
    """Smooth pitch bend from start through mid to end with an ADSR envelope."""
    length = max(1, int(seconds * RATE))
    envelope = _adsr(length, attack=.02, decay=.06, sustain=.6, release=.18)
    phase = 0.0
    samples = []
    for index in range(length):
        ratio = index / max(1, length - 1)
        if ratio < .5:
            freq = start_freq + (mid_freq - start_freq) * (ratio / .5)
        else:
            freq = mid_freq + (end_freq - mid_freq) * ((ratio - .5) / .5)
        phase += 2.0 * math.pi * freq / RATE
        value = (math.sin(phase) if wave == 'sine'
                 else _triangle(phase / (2 * math.pi)))
        samples.append(value * envelope[index] * volume)
    return samples


def build_windchime():
    samples = _bell(1568.0, .34, volume=.16, decay=.14)
    _mix(samples, _bell(2093.0, .30, volume=.13, decay=.12), offset=int(.06 * RATE))
    _mix(samples, _bell(2637.0, .26, volume=.10, decay=.10), offset=int(.13 * RATE))
    _mix(samples, _bell(3136.0, .22, volume=.07, decay=.09), offset=int(.19 * RATE))
    _mix(samples, _bell(784.0, .36, volume=.10, decay=.18), offset=int(.02 * RATE))
    _mix(samples, _silence(.03))
    return _finish(samples, peak=.72)


def build_meow():
    samples = _sweep(520.0, 780.0, 610.0, .42, volume=.30, wave='triangle')
    _mix(samples, _sweep(1040.0, 1560.0, 1220.0, .30, volume=.06, wave='sine'),
         offset=int(.03 * RATE))
    _mix(samples, _silence(.03))
    return _finish(samples, peak=.70)


def build_oven():
    samples = _bell(1046.5, .34, volume=.26, decay=.20)
    _mix(samples, _bell(1318.5, .36, volume=.20, decay=.22), offset=int(.16 * RATE))
    _mix(samples, _bell(2093.0, .24, volume=.08, decay=.12), offset=int(.16 * RATE))
    _mix(samples, _silence(.02))
    return _finish(samples, peak=.74)


def build_water():
    samples = _noise(.36, volume=.10, smooth=12, seed=43)
    for index, freq in enumerate((1174.7, 1568.0, 1318.5)):
        drop = _tone(freq, .12, volume=.16, wave='sine', decay=.08)
        _mix(samples, drop, offset=int((.05 + index * .09) * RATE))
    _mix(samples, _noise(.12, volume=.06, smooth=16, seed=47), offset=int(.22 * RATE))
    _mix(samples, _silence(.02))
    return _finish(samples, peak=.70)


def build_stairs():
    samples = []
    for index, freq in enumerate((132.0, 112.0, 94.0)):
        step = _tone(freq, .13, volume=.36, wave='sine', decay=.06)
        _mix(step, _noise(.09, volume=.08, smooth=10, seed=53 + index))
        _mix(samples, step, offset=int(index * .16 * RATE))
    _mix(samples, _silence(.03))
    return _finish(samples, peak=.72)


def build_music():
    samples = []
    for index, freq in enumerate((523.25, 659.25, 783.99, 1046.5)):
        note = _tone(freq, .22, volume=.20, wave='triangle', decay=.35)
        _mix(samples, note, offset=int(index * .11 * RATE))
    _mix(samples, _bell(1318.5, .20, volume=.07, decay=.20), offset=int(.40 * RATE))
    _mix(samples, _silence(.03))
    return _finish(samples, peak=.72)


def build_gacha():
    samples = _tone(659.25, .10, volume=.22, wave='triangle', decay=.12)
    _mix(samples, _tone(880.0, .10, volume=.22, wave='triangle', decay=.12),
         offset=int(.08 * RATE))
    _mix(samples, _tone(1174.7, .12, volume=.20, wave='triangle', decay=.14),
         offset=int(.16 * RATE))
    _mix(samples, _bell(1760.0, .18, volume=.14, decay=.16), offset=int(.24 * RATE))
    _mix(samples, _noise(.08, volume=.05, smooth=14, seed=61), offset=int(.30 * RATE))
    _mix(samples, _silence(.03))
    return _finish(samples, peak=.74)


def build_switch():
    samples = _noise(.05, volume=.10, smooth=6, seed=67)
    _mix(samples, _tone(880.0, .12, volume=.20, wave='sine', decay=.10),
         offset=int(.02 * RATE))
    _mix(samples, _tone(1320.0, .16, volume=.12, wave='sine', decay=.12),
         offset=int(.10 * RATE))
    _mix(samples, _silence(.02))
    return _finish(samples, peak=.70)


BUILDERS = {
    'world-sfx-pat.wav': build_pat,
    'world-sfx-eat.wav': build_eat,
    'world-sfx-note.wav': build_note,
    'world-sfx-chime.wav': build_chime,
    'world-sfx-door.wav': build_door,
    'world-sfx-windchime.wav': build_windchime,
    'world-sfx-meow.wav': build_meow,
    'world-sfx-oven.wav': build_oven,
    'world-sfx-water.wav': build_water,
    'world-sfx-stairs.wav': build_stairs,
    'world-sfx-music.wav': build_music,
    'world-sfx-gacha.wav': build_gacha,
    'world-sfx-switch.wav': build_switch,
}


def write_wav(path, samples):
    frames = bytearray()
    for value in samples:
        frames.extend(struct.pack('<h', int(round(value * 32767))))
    with wave.open(str(path), 'wb') as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(bytes(frames))
    return len(frames) + 44


def build(destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    report = []
    for name in FILES:
        samples = BUILDERS[name]()
        path = destination / name
        size = write_wav(path, samples)
        if size >= MAX_BYTES:
            raise ValueError(f'{name} 超过 40 KB：{size} bytes')
        report.append(dict(name=name, bytes=size,
                           seconds=round(len(samples) / RATE, 3)))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description='生成星糖小世界 8-bit 音效')
    parser.add_argument('--output', default=str(ROOT / 'web'))
    args = parser.parse_args(argv)
    try:
        report = build(args.output)
    except (OSError, ValueError) as exc:
        print(f'build_world_sfx failed: {exc}', file=sys.stderr)
        return 1
    for item in report:
        print(f"Generated {item['name']} ({item['bytes']} bytes, {item['seconds']}s)")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
