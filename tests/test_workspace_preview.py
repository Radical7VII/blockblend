"""Geometry thumbnails must sample Bedrock UVs and composite straight alpha."""
import numpy as np

from blender_addon import workspace_preview as preview


def test_preview_camera_has_no_roll_and_keeps_vertical_edges_upright():
    camera = preview.camera()
    np.testing.assert_allclose(camera @ camera.T, np.identity(3), atol=1e-10)
    axis = camera @ [0, 1, 0]
    assert abs(axis[0]) < 1e-10 and axis[1] > .95 and 0 < axis[2] < .35
    assert camera[2, 2] < -.8


def model(*cubes):
    return dict(description=dict(texture_width=2, texture_height=2),
                bones=[dict(name='body', cubes=list(cubes))])


def sheet(z, uv):
    return dict(origin=[0, 0, z], size=[10, 10, .1],
                uv={'north': dict(uv=uv, uv_size=[1, 1])})


def test_transparent_cutout_reveals_rear_plane_and_blends_partial_coverage():
    front, rear = sheet(0, [0, 0]), sheet(1, [1, 0])
    skin = np.zeros((2, 2, 4), np.float32)
    skin[0, 0] = [1, 0, 0, 0]
    skin[0, 1] = [0, 0, 1, 1]
    assert not preview.render(model(front), skin).any()
    mid = preview.SIZE // 2
    clear = preview.render(model(front, rear), skin)[mid, mid]
    assert clear[0] == 0 and clear[2] > .65 and clear[3] == 1
    skin[0, 0, 3] = .5
    alone = preview.render(model(front), skin)[mid, mid]
    assert alone[0] > .65 and alone[3] == .5
    blend = preview.render(model(rear, front), skin)[mid, mid]
    np.testing.assert_allclose(blend, [alone[0]/2, 0, clear[2]/2, 1], atol=1e-5)
    skin[0, 0, 3] = 1
    solid = preview.render(model(front, rear), skin)[mid, mid]
    assert solid[0] > .65 and solid[2] == 0 and solid[3] == 1


def test_rotated_and_mirrored_face_sampling():
    pixels = np.eye(4, dtype=np.float32).reshape(2, 2, 4)
    side, *indices = preview.FACES[2]
    assert side == 'north'
    uv = dict(uv=[0, 0], uv_size=[2, 2])
    def sample():
        return preview.sample(pixels, (2, 2), uv, side, indices, np.array([.75]), np.array([.25]))[0]
    np.testing.assert_array_equal(sample(), pixels[0, 0])
    uv['rotation'] = 90
    np.testing.assert_array_equal(sample(), pixels[1, 0])
    uv.update(uv=[2, 0], uv_size=[-2, 2], rotation=0)
    np.testing.assert_array_equal(sample(), pixels[0, 1])


def test_box_uv_and_untextured_fallback():
    cube = dict(origin=[0]*3, size=[4]*3, uv=[0, 0])
    skin = np.zeros((16, 16, 4), dtype=np.float32)
    skin[4:8, 4:8] = [0, 1, 0, 1]
    geo = model(cube)
    geo['description'].update(texture_width=16, texture_height=16)
    pixels = preview.render(geo, skin)
    assert pixels[:, :, 1].max() > .65 and pixels[:, :, 0].max() == 0
    assert preview.render(geo)[:, :, 3].max() == 1


def test_poly_mesh_uses_bottom_left_uv_and_respects_alpha():
    geo = model()
    geo['bones'][0]['poly_mesh'] = dict(
        normalized_uvs=True,
        positions=[[0, 0, 0], [8, 0, 0], [0, 8, 0]],
        uvs=[[.25, .25]], polys=[[[0,0,0],[1,0,0],[2,0,0],[0,0,0]]])
    texture = np.zeros((2, 2, 4), np.float32)
    texture[1, 0] = [0, 1, 0, .25]
    pixels = preview.render(geo, texture)
    assert pixels[:, :, 1].max() > .65 and pixels[:, :, 3].max() == .25
