"""receiver（双向同步 BB → BL 接收端）离线测试：协议校验纯函数。

运行时部分（threading server / 主线程 timer / bpy）只做真实 Blender 冒烟；
validate_payload 是纯逻辑，离线可测。
"""
from blender_addon.receiver import validate_payload


def _payload(**overrides):
    p = {
        "protocol": "blockblend", "version": 2, "source": "blockbench",
        "scene_id": "m", "scale": 1.0, "bones": [], "cubes": [],
        "animations": [],
    }
    p.update(overrides)
    return p


def test_validate_payload_accepts_valid():
    assert validate_payload(_payload()) is None
    assert validate_payload(_payload(source="blender")) is None
    assert validate_payload(_payload(domains=["model", "animation"])) is None


def test_validate_payload_rejects_wrong_protocol():
    assert validate_payload(_payload(protocol="other")) == "protocol mismatch"


def test_validate_payload_rejects_wrong_version():
    assert validate_payload(_payload(version=1)) == "protocol mismatch"


def test_validate_payload_rejects_non_dict():
    assert validate_payload(None) == "protocol mismatch"
    assert validate_payload("not json") == "protocol mismatch"
    assert validate_payload([]) == "protocol mismatch"
