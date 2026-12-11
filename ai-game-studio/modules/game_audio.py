"""Small original game-audio presets. Standard library only."""
from array import array
from io import BytesIO
from math import exp, sin, tau
from random import Random
import sys
import wave


RATE = 48_000
EFFECTS = {"ui-click": 0.13, "pickup": 0.46, "deny": 0.37,
           "footstep": 0.24, "impact": 0.34, "whoosh": 0.45}
MUSIC = {"puzzle-loop": 10.0}


def envelope(t, length, attack=0.007, release=0.03):
    return max(0.0, min(1.0, t / attack, (length - t) / release))


def effect(preset, length, seed):
    noise = Random(seed)
    low = slow = 0.0
    for index in range(round(length * RATE)):
        t = index / RATE
        if preset == "ui-click":
            v = (sin(tau * 980 * t) + .39 * sin(tau * 1530 * t)) * exp(-39 * t)
        elif preset == "pickup":
            v = 0.0
            for onset, freq in ((0, 660), (.075, 880), (.15, 1320)):
                dt = t - onset
                if 0 <= dt < .30:
                    v += envelope(dt, .30) * exp(-12 * dt) * (
                        sin(tau * freq * dt) + .24 * sin(tau * 2.01 * freq * dt))
        elif preset == "deny":
            v = 0.0
            for onset, freq in ((0, 349), (.136, 233)):
                dt = t - onset
                if 0 <= dt < .20:
                    v += envelope(dt, .20) * exp(-15 * dt) * (
                        sin(tau * freq * dt) + .29 * sin(tau * 2 * freq * dt))
        else:
            raw = noise.uniform(-1, 1)
            low += .12 * (raw - low)
            slow += .029 * (low - slow)
            if preset == "footstep":
                v = (2.5 * slow + .33 * (raw - low) + .48 * sin(tau * (93*t - 105*t*t))) * exp(-19*t)
            elif preset == "impact":
                v = (.95 * sin(tau * (115*t - 125*t*t)) + .6 * low) * exp(-15*t)
            else:  # whoosh
                v = (low + (raw - low) * (t / length) ** 2) * sin(tau * t / (2 * length)) ** 2
        yield v * envelope(t, length)


def midi(note):
    return 440.0 * 2 ** ((note - 69) / 12)


def puzzle_loop():
    # Four bars at 96 BPM. The quiet final beat leaves space for the next downbeat.
    beat = .625
    count = round(MUSIC["puzzle-loop"] * RATE)
    channels = ([0.0] * count, [0.0] * count)
    chords = ((48, 60, 64, 67), (45, 57, 60, 64), (41, 57, 60, 65), (43, 59, 62, 67))
    for bar, (bass, root, third, fifth) in enumerate(chords):
        notes = [(0, bass, .8, .34, 0), (2, bass, .65, .27, 0),
                 (.5, root, .55, .21, -.27), (1, third, .55, .25, .26),
                 (1.5, fifth, .68, .25, -.22), (2.5, third, .38, .17, .28),
                 (3, root + 12, .38, .16, -.20)]
        for offset, note, length, gain, pan in notes:
            start = round((bar * 4 + offset) * beat * RATE)
            freq = midi(note)
            for index in range(min(count - start, round(length * RATE))):
                t = index / RATE
                phase = tau * freq * t
                value = gain * envelope(t, length, .012, .09) * exp(-3.8*t) * (
                    sin(phase) + .24 * sin(2 * phase) + .07 * sin(3 * phase))
                channels[0][start + index] += value * (1 - pan)
                channels[1][start + index] += value * (1 + pan)
    return channels


def render(preset, seed):
    if preset in EFFECTS:
        channels = (list(effect(preset, EFFECTS[preset], seed)),)
    elif preset == "puzzle-loop":
        channels = puzzle_loop()
    else:
        raise ValueError("Unknown game audio preset")
    peak = max(max(map(abs, channel)) for channel in channels)
    scale = (10 ** ((-3 if len(channels) == 1 else -6) / 20)) * 32767 / peak
    pcm = array("h", (round(sample * scale) for frame in zip(*channels) for sample in frame))
    if sys.byteorder != "little":
        pcm.byteswap()
    output = BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((len(channels), 2, RATE, 0, "NONE", "not compressed"))
        wav.writeframes(pcm.tobytes())
    return output.getvalue(), {"preset": preset, "seed": seed, "sample_rate_hz": RATE,
                               "channels": len(channels), "bits_per_sample": 16,
                               "duration_s": len(channels[0]) / RATE, "loop": preset in MUSIC,
                               "backend": "procedural-cpu"}
