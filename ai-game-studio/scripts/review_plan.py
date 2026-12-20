"""Plan review frames for a constant-frame-rate timeline. No media I/O or inference."""
import argparse
from fractions import Fraction
import json
from math import ceil


def plan(frames, fps, cuts=(), beats=()):
    if frames < 1 or fps <= 0:
        raise ValueError("frames and fps must be positive")
    boundaries = [0, *(ceil(t * fps) for t in cuts), frames]
    if any(a >= b for a, b in zip(boundaries, boundaries[1:])):
        raise ValueError("use increasing internal cuts with at least one frame per shot")
    shots = []
    for start, end in zip(boundaries, boundaries[1:]):
        shots.append(sorted({start, (start + end - 1) // 2, end - 1}))
    clips = []
    for start, end in beats:
        if not 0 <= start < end <= Fraction(frames, 1) / fps:
            raise ValueError("motion range outside timeline")
        a, b = ceil(start * fps), ceil(end * fps)
        if b - a < 2:
            raise ValueError("a motion range needs at least two frames")
        clips.append([a, b])
    return {"fps": str(fps), "frames": frames, "index_base": 0,
            "stills_by_shot": shots,
            "cut_pairs": [[k - 1, k] for k in boundaries[1:-1]],
            "clips_start_end_exclusive": clips, "reviewed": False}


def time_value(value):
    try:
        return Fraction(value)
    except (ValueError, ZeroDivisionError) as error:
        raise argparse.ArgumentTypeError("use seconds or a valid fraction") from error


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--frames", type=int, required=True)
    p.add_argument("--fps", type=time_value, required=True, help="e.g. 24 or 24000/1001")
    p.add_argument("--cuts", type=time_value, nargs="*", default=[], help="internal cuts in seconds")
    p.add_argument("--motion", type=time_value, action="append", nargs=2,
                   metavar=("START", "END"), default=[], help="seconds, end exclusive")
    args = p.parse_args()
    try:
        print(json.dumps(plan(args.frames, args.fps, args.cuts, args.motion), indent=2))
    except ValueError as error:
        p.error(str(error))
