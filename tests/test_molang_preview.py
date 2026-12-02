"""Local MolangJS preview protocol; run with python -m unittest tests.test_molang_preview."""
import unittest

from blender_addon import molang_preview


def request(time, keys, session="animation"):
    return {"session": session, "time": time, "life_time": time,
            "bones": {"Bone": {"rotation": keys}}, "variables": {}}


class MolangPreviewTests(unittest.TestCase):
    def tearDown(self):
        molang_preview.close()

    def test_current_time_then_linear_interpolation(self):
        keys = [
            {"time": 0, "expr": {"x": "query.anim_time * 10", "y": 0, "z": 0},
             "interpolation": "linear"},
            {"time": 1, "value": [20, 0, 0], "interpolation": "linear"},
        ]
        out = molang_preview._evaluate(request(.5, keys))
        self.assertAlmostEqual(out["Bone"]["rotation"][0], 12.5)

    def test_step_and_post(self):
        keys = [
            {"time": 0, "value": [1, 0, 0], "post": [7, 0, 0],
             "interpolation": "step"},
            {"time": 1, "value": [20, 0, 0], "interpolation": "linear"},
        ]
        self.assertEqual(molang_preview._evaluate(request(0, keys))["Bone"]["rotation"][0], 1)
        self.assertEqual(molang_preview._evaluate(request(.5, keys))["Bone"]["rotation"][0], 7)
        self.assertEqual(molang_preview._evaluate(request(1, keys))["Bone"]["rotation"][0], 20)
        self.assertEqual(molang_preview._evaluate(request(2, keys))["Bone"]["rotation"][0], 20)

    def test_variables_and_same_frame_idempotence(self):
        keys = [{"time": 0, "expr": {
            "x": "variable.counter=variable.counter+1;return variable.counter;",
            "y": 0, "z": 0}, "interpolation": "linear"}]
        first = request(0, keys)
        self.assertEqual(molang_preview._evaluate(first)["Bone"]["rotation"][0], 1)
        self.assertEqual(molang_preview._evaluate(first)["Bone"]["rotation"][0], 1)
        self.assertEqual(molang_preview._evaluate(request(.25, keys))["Bone"]["rotation"][0], 2)
        self.assertEqual(molang_preview._evaluate(request(0, keys))["Bone"]["rotation"][0], 1)

    def test_loop_keeps_variables_when_life_time_advances(self):
        keys = [{"time": 0, "expr": {
            "x": "variable.counter=variable.counter+1;return variable.counter;",
            "y": 0, "z": 0}, "interpolation": "linear"}]
        first = request(.75, keys)
        second = request(.25, keys)
        second["life_time"] = 1.25
        self.assertEqual(molang_preview._evaluate(first)["Bone"]["rotation"][0], 1)
        self.assertEqual(molang_preview._evaluate(second)["Bone"]["rotation"][0], 2)


    def test_overlay_sessions_keep_their_own_preview_state(self):
        keys = [{"time": 0, "expr": {
            "x": "variable.counter=variable.counter+1;return variable.counter;",
            "y": 0, "z": 0}, "interpolation": "linear"}]
        for session in ("active", "overlay"):
            out = molang_preview._evaluate(request(0, keys, session))
            self.assertEqual(out["Bone"]["rotation"][0], 1)
        for session in ("active", "overlay"):
            out = molang_preview._evaluate(request(.25, keys, session))
            self.assertEqual(out["Bone"]["rotation"][0], 2)


if __name__ == "__main__":
    unittest.main()
