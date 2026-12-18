"""2D affine helpers in PDF page space (y up), row-vector convention:  p_new = [x y 1] @ M.

An object's total transform is stored as 6 numbers (a b c d e f) = [[a b 0],[c d 0],[e f 1]].
"""
import math
import numpy as np


def M3(t):
    a, b, c, d, e, f = t
    return np.array([[a, b, 0.0], [c, d, 0.0], [e, f, 1.0]])


def to6(M):
    return (M[0, 0], M[0, 1], M[1, 0], M[1, 1], M[2, 0], M[2, 1])


def move(dx, dy):
    return M3((1, 0, 0, 1, dx, dy))


def rotate_ccw(deg, cx, cy):
    t = math.radians(deg); c, s = math.cos(t), math.sin(t)
    return M3((1, 0, 0, 1, -cx, -cy)) @ M3((c, s, -s, c, 0, 0)) @ M3((1, 0, 0, 1, cx, cy))


def scale(sx, sy, cx, cy):
    return M3((1, 0, 0, 1, -cx, -cy)) @ M3((sx, 0, 0, sy, 0, 0)) @ M3((1, 0, 0, 1, cx, cy))


def compose_rows(old, P):
    """old: (n,6) array, P: 3x3 -> old @ P for every row (apply P after the existing transform)."""
    a, b, c, d, e, f = (old[:, k] for k in range(6))
    pa, pb, pc, pd, pe, pf = P[0, 0], P[0, 1], P[1, 0], P[1, 1], P[2, 0], P[2, 1]
    out = np.empty_like(old)
    out[:, 0] = a * pa + b * pc; out[:, 1] = a * pb + b * pd
    out[:, 2] = c * pa + d * pc; out[:, 3] = c * pb + d * pd
    out[:, 4] = e * pa + f * pc + pe; out[:, 5] = e * pb + f * pd + pf
    return out


def det_scale(t):
    return math.sqrt(abs(t[0] * t[3] - t[1] * t[2]))


def is_identity(rows, tol=1e-9):
    return (np.abs(rows - np.array([1, 0, 0, 1, 0, 0])) < tol).all(axis=1)
