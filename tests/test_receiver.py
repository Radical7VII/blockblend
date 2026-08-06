"""receiver（双向同步 BB → BL 接收端）离线测试：协议校验纯函数。

运行时部分（threading server / 主线程 timer / bpy）只做真实 Blender 冒烟；
validate_payload / _is_stale 是纯逻辑，离线可测。
"""
from blender_addon import receiver
from blender_addon.receiver import validate_payload, _is_stale


def _reset_seq():
    receiver._last_seq = 0


def _payload(**overrides):
    p = {
        "protocol": "blockblend", "version": 3, "source": "blockbench",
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


def test_validate_payload_accepts_valid_seq():
    assert validate_payload(_payload(seq=1)) is None
    assert validate_payload(_payload(seq=0)) is None


def test_validate_payload_rejects_bad_seq():
    assert validate_payload(_payload(seq=-1)) == "invalid seq"
    assert validate_payload(_payload(seq="1")) == "invalid seq"
    assert validate_payload(_payload(seq=1.5)) == "invalid seq"


def test_is_stale_rejects_out_of_order_and_duplicates():
    # 乱序/重复推送：旧序号（后到）必须被拒，防止覆盖新快照
    _reset_seq()
    assert _is_stale(_payload(seq=5)) is False   # 新序号接受
    assert _is_stale(_payload(seq=4)) is True    # 旧序号乱序到达 → 拒
    assert _is_stale(_payload(seq=5)) is True    # 重复推送（重试）→ 拒
    assert _is_stale(_payload(seq=6)) is False   # 更新的序号接受


def test_is_stale_accepts_legacy_without_seq():
    # 无 seq（旧 BB 端）→ 不判断，恒接受（兼容）
    _reset_seq()
    assert _is_stale(_payload()) is False
    assert _is_stale(_payload()) is False
