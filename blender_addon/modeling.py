"""Pixel geometry and X-axis reflection for the native modeling operators."""
import math
import re
import uuid

from .jsonimport import _CUBE_FACES, _CUBE_VERTS


def pixel_box(size, scale):
    """Return canonical cube vertices and outward faces in Blender axis order."""
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError("像素比例必须为正数")
    if any(not math.isfinite(n) or n <= 0 for n in size):
        raise ValueError("方块尺寸必须为正数")
    dims = (size[0] / scale, size[2] / scale, size[1] / scale)
    return [tuple(c * d for c, d in zip(v, dims)) for v in _CUBE_VERTS], _CUBE_FACES


def mirrored_name(name):
    swaps = {"left": "right", "right": "left", "l": "r", "r": "l"}

    def swap(match):
        word = match.group()
        result = swaps[word.lower()]
        if word.isupper():
            return result.upper()
        return result.capitalize() if word[0].isupper() else result

    pattern = (r"(?<![^\W_])(?i:left|right)(?![^\W_])"
               r"|(?<![A-Z])(?:Left|Right)(?=[A-Z])"
               r"|(?<=\.)(?i:l|r)(?=\.|$)")
    return re.sub(pattern, swap, name)


def reflected_x(vector):
    x, y, z = vector
    return -x, y, z


def reflected_rotation(euler):
    x, y, z = euler
    return x, -y, -z


def assign_cube_id(obj, metadata):
    cube_id = "c" + uuid.uuid4().hex
    metadata["id"] = cube_id
    if hasattr(obj, "blockblend_id"):
        obj.blockblend_id = cube_id
    obj["blockblend_id"] = cube_id
    obj["blockblend_bb"] = metadata
