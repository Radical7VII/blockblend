"""Golden templates acquired in the actual Blockbench 5.2.4 desktop editor.

On an empty Bedrock project, add SIZES in order. Generate a box template with
rearrangement on and duplicate merging off. Hash top-down RGBA, not encoded PNG.
"""
import hashlib
import random

import numpy as np
import pytest

from blender_addon import box_uv as uv


SIZES = [(8, 8, 8), (8, 12, 4), *((4, 12, 4),)*4, (6, 1, 4),
         (3.5, 2.7, 3), (2, 3, 2), (9, 1, 1), (1, 1, 1)]


@pytest.mark.parametrize('density,power,padding,edge,sha', [
    (1, True, False, 64, 'ccc9bb04e252c194a25435d9b0e5acf05371d54197a9185ad2c68ef9b826af8d'),
    (2, False, True, 56, '0863b2dc493cd40a5a1ae04013c7a59c6eb91a0841c0f7d85f85e8f955158b25'),
    (4, True, True, 64, '101715812b4c44efd4f96d8d4ebf0ff164031a870eab583c7131dfe8428df3a7'),
])
def test_desktop_template(density, power, padding, edge, sha):
    parts = [p for i, size in enumerate(SIZES) for p in uv.islands(str(i), size)]
    n, rects, offsets = uv.pack(parts, density=density, power=power, padding=padding)
    assert n == edge
    assert [offsets[str(i)] for i in range(len(SIZES))] == (
        [(0,0), (0,17), (25,17), (33,0), (0,34), (17,34), (34,34), (42,17), (42,23), (34,40), (42,29)]
        if padding else
        [(0,0), (0,16), (24,16), (0,32), (32,0), (16,32), (32,32), (32,39), (40,16), (32,37), (40,21)])
    canvas = np.zeros((n*density, n*density, 4), np.uint8)
    for mapping in rects.values():
        for side, rect in mapping.items():
            uv.paint_guide(canvas, side, rect, density)
    assert hashlib.sha256(canvas).hexdigest() == sha


def test_signed_boxes_and_subpixel_protection():
    for size in [(-3.7, -5, -2), (.125, 4, 2), (0, 3, 4), (-4, 2, 1), (2, 4, 8)]:
        parts = uv.islands('x', size, mirror=True)
        n, rects, offsets = uv.pack(parts)
        if size[0] < -3 and size[1] < 0:
            assert offsets['x'] == (12, 7)
        if 0 <= size[0] < 1:
            assert not offsets
        used = np.zeros((n, n), np.uint8)
        for rect in rects['x'].values():
            x, y, u, v = map(int, uv.bounds(rect))
            assert 0 <= x < u <= n and 0 <= y < v <= n
            used[y:v, x:u] += 1
        assert used.max() == 1
    assert len(uv.islands('protected', [2, 4, 4], required={'north': (9, 2)})) == 6


@pytest.mark.parametrize('padding', [True, False])
def test_packer_interleaves_square_edges(padding):
    rng = random.Random(802)
    packer = uv.Packer(128, padding)
    used = set()
    for _ in range(35):
        w, h = rng.randint(1, 9), rng.randint(1, 9)
        def fits(x, y):
            return all((x+i, y+j) not in used for i in range(w+padding) for j in range(h+padding))
        expected = next(pos for line in range(100) for space in range(line+1)
                        for pos in ((space, line), (line, space)) if fits(*pos))
        x, y = packer.place(w, h)
        assert (x, y) == expected
        used.update((x+i, y+j) for i in range(w+padding) for j in range(h+padding))
    with pytest.raises(ValueError):
        packer.place(129, 1)


def test_transfer_quarter_turn_and_flip():
    data = np.arange(2*4*4, dtype=np.uint8).reshape(2, 4, 4)
    target = np.zeros((4, 2, 4), dtype=np.uint8)
    uv.transfer(target, (0, 0, 2, 4), data, ((0, 2), (0, 0), (4, 2)))
    np.testing.assert_array_equal(target, np.rot90(data, -1))
    uv.transfer(target, (2, 0, 0, 4), data, ((0, 2), (0, 0), (4, 2)))
    np.testing.assert_array_equal(target, np.rot90(data, -1)[:, ::-1])


@pytest.mark.parametrize('mirrored', (True, False))
def test_moved_box_check_every_corner_and_keep_hd_offset(mirrored):
    from blender_addon import bedrock_uv
    size = [5, 4, 3]
    offset = [10.5, 9.25]
    net = bedrock_uv.faces(offset, size, mirrored)
    # A 180-degree equivalent can arise when normalizing the bottom face.
    face = net['down']
    face['rotation'] = 180
    face['uv'] = face['uv'][2:] + face['uv'][:2]
    assert bedrock_uv.moved_box(net, size, mirrored) == offset
    net['west']['uv'][0] += .25
    assert bedrock_uv.moved_box(net, size, mirrored) is None
    del net['east']
    assert bedrock_uv.moved_box(net, size, mirrored) is None


@pytest.mark.parametrize('extent,sign,inflate,step,factor,expected', [
    (4, 1, 0, 1, 1.2, 5),
    (6, 1, 0, 1, 1.2, 7),
    (8, 1, 0, 1, 1.2, 10),
    (13, 1, 0, 1, 1.2, 16),
    (8.5, 1, .25, 1, 1.2, 10),
    (8, -1, 0, .5, -1.2, -9.5),
    (7, -1, .5, .25, 1.2, -9.5),
    (4, 1, 0, .125, -1.2, 4.75),
    (4, 1, 0, .125, .0001, .125),
])
def test_snap_only_model_extent(extent, sign, inflate, step, factor, expected):
    from blender_addon.pixel_snap import snap_factor
    snapped = snap_factor(factor, extent, sign, inflate, step)
    assert snapped * factor > 0
    assert sign*abs(snapped)*extent-2*inflate == pytest.approx(expected)
    assert snap_factor(factor, 0, sign, inflate, step) == factor


def test_floor_after_float32_rotation_preserves_intended_dimensions():
    from blender_addon import bedrock_uv
    for value in (4.9999997, -5.0000003, 1023.99995, 10.4999997):
        assert bedrock_uv.grid_value(value) == round(value * 16)/16
    for authored in (4.999, -5.00012, 7.2, 0.0000001):
        assert bedrock_uv.grid_value(authored) == authored


@pytest.mark.parametrize('power,density,expected', [
    (None, 1, (98, 61)), (None, 2, (196, 122)), (True, 1, (128, 128)),
    (True, 2, (256, 256)), (False, 1, (112, 112)), (False, 2, (208, 208)),
])
def test_tight_and_blockbench_canvases_use_same_two_nets(power, density, expected):
    parts = [*uv.islands('Cube', (8, 8, 8)), *uv.islands('Cube.001', (29, 25, 20))]
    size, layout, offsets = uv.arrange(parts, density=density, power=power)
    assert tuple(x*density for x in size) == expected
    assert offsets == {'Cube': (0, 45), 'Cube.001': (0, 0)}
    assert layout['Cube.001']['up'] == (49, 20, 20, 0)
    assert layout['Cube.001']['down'] == (78, 0, 49, 20)
    assert layout['Cube']['north'] == (8, 53, 16, 61)
    for group in layout.values():
        for s, rect in group.items():
            left, top, right, bottom = uv.bounds(rect)
            assert 0 <= left < right <= size[0] and 0 <= top < bottom <= size[1], s


def test_proposed_placement_respects_padding_peers_and_limit():
    parts = uv.islands('A', (3, 3, 3))
    for pos in [(-1, 6), (4, 0), (0, 0), (4095, 0)]:
        _, _, offsets = uv.arrange(parts, padding=True, reserved=[(0, 0, 4, 2)],
                                    preferred={'A': pos})
        assert offsets['A'] == (0, 3)
    size, _, offsets = uv.arrange(parts, padding=True, reserved=[(0, 0, 4, 2)],
                                   preferred={'A': (7, 1)})
    assert offsets['A'] == (7, 1) and size == (19, 7)
    with pytest.raises(ValueError):
        uv.arrange(uv.islands('Huge', (256, 4, 1)), density=16)


def test_draw_image_outside_source_is_clipped_not_stretched():
    source = np.full((2, 2, 4), [91, 188, 244, 255], dtype=np.uint8)
    target = np.full((4, 4, 4), 127, dtype=np.uint8)
    uv.transfer(target, (0, 0, 4, 4), source, ((-1, -1), (3, -1), (-1, 3)))
    np.testing.assert_array_equal(target[1:3, 1:3], source)
    assert np.count_nonzero(target[:, :, 3]) == 4
