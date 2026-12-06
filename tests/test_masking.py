"""Unit tests for the deterministic customer-name masker."""

import itertools
import json

from app.core.fake_names import CITIES, iter_fake_names
from app.core.masking import (
    NameMasker,
    StreamingMasker,
    mask_log_event,
    set_global_masker,
)


def test_fake_name_pool_is_realistic_and_unique():
    names = list(itertools.islice(iter_fake_names(), 1000))
    assert len(set(names)) == len(names)
    assert all(name.endswith(("有限公司", "股份有限公司")) for name in names)
    assert all(not name.startswith("客户") for name in names)
    assert all(any(name.startswith(city) for city in CITIES) for name in names)


def test_masker_is_stable_and_resolves_fake_names():
    groups = {
        "广州谷雨生物科技集团股份有限公司": ("谷雨",),
        "深圳市杉岩数据技术有限公司": ("杉岩",),
    }
    masker = NameMasker.from_groups(groups, visible=["深圳市杉岩数据技术有限公司"])

    fake_sz = masker.alias("深圳市杉岩数据技术有限公司")
    fake_gy = masker.alias("广州谷雨生物科技集团股份有限公司")
    assert fake_sz and fake_gy
    assert fake_sz != fake_gy
    assert "有限公司" in fake_sz
    assert fake_sz not in groups
    assert masker.resolve(fake_sz) == "深圳市杉岩数据技术有限公司"
    assert masker.resolve("深圳市杉岩数据技术有限公司") == "深圳市杉岩数据技术有限公司"
    assert masker.resolve("不存在") is None

    payload = {
        "customer": "深圳市杉岩数据技术有限公司",
        "total": 1234,
        "changePct": -12.5,
        "nested": ["广州谷雨生物科技集团股份有限公司", {"name": "杉岩", "burn": 1.2}],
    }
    masked = masker.mask_value(payload)
    rendered = json.dumps(masked, ensure_ascii=False)
    assert "深圳市杉岩数据技术有限公司" not in rendered
    assert "广州谷雨生物科技集团股份有限公司" not in rendered
    assert masked["total"] == 1234
    assert masked["changePct"] == -12.5
    assert masked["nested"][1]["burn"] == 1.2
    assert fake_sz in rendered
    assert fake_gy in rendered


def test_text_masking_prefers_longest_name():
    names = ["上海新黄浦实业集团股份有限公司", "新黄浦", "上海新黄浦"]
    masker = NameMasker.from_names(names)
    text = "上海新黄浦实业集团股份有限公司与上海新黄浦及新黄浦"
    masked = masker.mask_text(text)
    assert masked is not None
    for name in names:
        assert name not in masked
    assert masked == (
        f"{masker.alias(names[0])}与{masker.alias(names[2])}及{masker.alias(names[1])}"
    )


def test_streaming_masker_handles_split_names():
    name = "广州谷雨生物科技集团股份有限公司"
    masker = NameMasker.from_names([name])
    stream = StreamingMasker(masker)
    text = f"前文{name}后文"
    out = "".join(stream.feed(text[index : index + 2]) for index in range(0, len(text), 2))
    out += stream.flush()
    assert name not in out
    assert out == f"前文{masker.alias(name)}后文"


def test_log_processor_masks_every_value():
    name = "广州谷雨生物科技集团股份有限公司"
    masker = NameMasker.from_names([name])
    fake = masker.alias(name)
    assert fake
    set_global_masker(masker)
    try:
        record = {
            "event": "agent_tool_failed",
            "error": f"客户「{name}」不在你的可见范围内",
            "rows": [{"customer": name, "total": 1}],
        }
        masked = mask_log_event(None, "warning", record)
        rendered = json.dumps(masked, ensure_ascii=False)
        assert name not in rendered
        assert fake in rendered
        assert masked["rows"][0]["total"] == 1
    finally:
        set_global_masker(None)
