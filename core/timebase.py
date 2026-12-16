"""Exact clock conversions. Quantize only at the final sample or video frame.

Sample deadlines use ceil (never fire early); output frame numbers use nearest
with ties toward positive infinity, as in the editor's Math.round. Use the
original tick, not a previously rounded sample, when targeting a video frame.
"""

from fractions import Fraction
from math import ceil, floor


def _number(value):
    # Interpret JSON decimals as written, not the float's binary expansion.
    return Fraction(str(value)) if type(value) is float else Fraction(value)


def _rate(value):
    rate = _number(value)
    if rate <= 0 or isinstance(value, bool):
        raise ValueError("Rate must be positive")
    return rate


def fps_rational(fps, denominator=1):
    if isinstance(fps, (list, tuple)):
        fps, denominator = fps
    if denominator == 1 and str(fps) in ("23.976", "29.97"):
        return Fraction(24000 if str(fps) == "23.976" else 30000, 1001)
    return _rate(fps) / _rate(denominator)


def ticks_to_seconds(ticks, bpm, ppqn=480):
    return _number(ticks) * 60 / (_rate(bpm) * _rate(ppqn))


def seconds_to_ticks(seconds, bpm, ppqn=480):
    return _number(seconds) * _rate(bpm) * _rate(ppqn) / 60


def ticks_to_samples(ticks, sample_rate, bpm, ppqn=480):
    return ceil(ticks_to_seconds(ticks, bpm, ppqn) * _rate(sample_rate))


def samples_to_ticks(samples, sample_rate, bpm, ppqn=480):
    return seconds_to_ticks(_number(samples) / _rate(sample_rate), bpm, ppqn)


def seconds_to_frames(seconds, fps=30, denominator=1):
    return floor(_number(seconds) * fps_rational(fps, denominator) + Fraction(1, 2))


def samples_to_frames(samples, sample_rate, fps=30, denominator=1):
    return seconds_to_frames(_number(samples) / _rate(sample_rate), fps, denominator)


def frames_to_samples(frames, sample_rate, fps=30, denominator=1):
    return ceil(_number(frames) * _rate(sample_rate) / fps_rational(fps, denominator))


def ticks_to_frames(ticks, bpm, ppqn=480, fps=30, denominator=1):
    return seconds_to_frames(ticks_to_seconds(ticks, bpm, ppqn), fps, denominator)
