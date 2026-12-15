import numpy as np
import pytest

from blender_addon import exporter_hitbox as hb


class Marker(dict):
    type = 'EMPTY'
    empty_display_size = .25
    name = 'volume'


def test_only_tagged_empties_are_markers():
    assert hb.is_marker(Marker(blockblend_type='hitbox'))
    assert hb.is_marker(Marker(blockblend_type='trail'))
    assert not hb.is_marker(Marker(blockblend_type='locator'))
    assert not hb.is_marker(Marker())
    mesh = Marker(blockblend_type='hitbox')
    mesh.type = 'MESH'
    assert not hb.is_marker(mesh)


def test_rotated_parent_signed_scale_and_model_axes():
    parent = np.array([[0, -1, 0, 1], [1, 0, 0, 2], [0, 0, 1, 3], [0, 0, 0, 1]])
    local = np.diag([-4., 2., .5, 1.])
    local[:3, 3] = [.125, .2, -.5]
    matrix = parent @ local
    box = hb._geometry(matrix, .25, 2)
    assert box['center'] == [1.6, 5, 4.25]
    assert box['half_extents'] == [2, .25, 1]
    axes = np.array(box['axes'])
    np.testing.assert_allclose(axes @ axes.T, np.eye(3), atol=1e-5)
    assert np.linalg.det(axes) == pytest.approx(1, abs=1e-5)
    assert abs(axes[0, 2]) == 1 and abs(axes[1, 1]) == 1
    assert hb._geometry(matrix, .25, 2, 'AUTO') == dict(base=[1.6, 5, 6.25], tip=[1.6, 5, 2.25])
    assert hb._geometry(matrix, .25, 2, 'Y') == dict(base=[2.6, 5, 4.25], tip=[.6, 5, 4.25])
    assert hb._geometry(matrix, .25, 2, 'Z') == dict(base=[1.6, 4.75, 4.25], tip=[1.6, 5.25, 4.25])


def test_collapsed_and_sheared_axes_stay_right_handed():
    m = np.eye(4)
    m[0, 1] = .5
    m[2, 2] = 0
    result = hb._geometry(m, 1, 1)
    axes = np.array(result['axes'])
    np.testing.assert_allclose(np.cross(axes[0], axes[1]), axes[2], atol=1e-5)
    np.testing.assert_allclose(axes @ axes.T, np.eye(3), atol=1e-5)
    assert result['half_extents'] == pytest.approx([1, 0, 1.25**.5])


def test_sparse_window_metadata_and_exact_subframes():
    anim = dict(name='swing', length=.25)
    box = Marker(blockblend_type='hitbox', blockblend_damage_mult=2, blockblend_stop_ticks=0)
    trail = Marker(blockblend_type='trail', blockblend_hit_group='pair', blockblend_vfx_tag='glow')
    def evaluate(frame):
        box['blockblend_active'] = 3 <= frame < 8
        trail['blockblend_active'] = frame == 3
        return [(box, np.eye(4)), (trail, np.eye(4))]
    frames = hb._sample(anim, 30, 30, 1, evaluate)
    assert list(frames) == list('23456')
    assert frames['2']['hitboxes'] == [dict(name='volume', hit_group='swing', damage_mult=2,
        impact_mult=1, stop_ticks=0, vfx_tag='', center=[0]*3, half_extents=[.25]*3,
        axes=np.eye(3).tolist())]
    assert frames['2']['trails'] == [dict(name='volume', hit_group='pair', damage_mult=1,
        impact_mult=1, stop_ticks=2, vfx_tag='glow', base=[-.25, 0, 0], tip=[.25, 0, 0])]
    assert frames['3']['trails'] == []
    assert list(hb._sample(anim, 24, 30, 1, evaluate)) == list('34567')
    assert list(hb._sample(anim, 24, 12, 1, evaluate)) == ['1', '2', '3']
    assert not hb._sample(dict(anim, length=.03), 30, 30, 1, evaluate)
    assert hb.bake(None, None, {}, [anim], []) is None


@pytest.mark.parametrize('fps,scale', [(0, 1), (-1, 1), (30, 0), (30, float('nan'))])
def test_invalid_sampling_settings(fps, scale):
    with pytest.raises(ValueError):
        hb.bake(None, None, {}, [], [], fps=fps, scale=scale)
