"""Unit tests for the deterministic customer-name masker."""

import json

from app.core.masking import (
    NameMasker,
    StreamingMasker,
    alias_for,
    alias_index,
    mask_log_event,
    set_global_masker,
)


def test_alias_sequence_is_excel_like():
    assert alias_for(0) == "客户A"
    assert alias_for(25) == "客户Z"
    assert alias_for(26) == "客户AA"
    assert alias_for(27) == "客户AB"
    assert alias_index("客户A") == 0
    assert alias_index("客户Z") == 25
    assert alias_index("客户AA") == 26
    assert alias_index("not-an-alias") is None


def test_masker_is_stable_and_resolves_aliases():
    groups = {
        "广州谷雨生物科技集团股份有限公司": ("谷雨",),
        "深圳市杉岩数据技术有限公司": ("杉岩",),
    }
    masker = NameMasker.from_groups(groups, visible=["深圳市杉岩数据技术有限公司"])

    assert masker.alias("深圳市杉岩数据技术有限公司") == "客户A"
    assert masker.alias("广州谷雨生物科技集团股份有限公司") == "客户B"
    assert masker.resolve("客户A") == "深圳市杉岩数据技术有限公司"
    assert masker.resolve("深圳市杉岩数据技术有限公司") == "深圳市杉岩数据技术有限公司"
    assert masker.resolve("客户C") is None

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


def test_text_masking_prefers_longest_name():
    masker = NameMasker.from_names(
        ["上海新黄浦实业集团股份有限公司", "新黄浦", "上海新黄浦"]
    )
    text = "上海新黄浦实业集团股份有限公司与上海新黄浦及新黄浦"
    masked = masker.mask_text(text)
    assert masked is not None
    assert "上海新黄浦" not in masked
    assert "新黄浦" not in masked
    assert masked.count("客户") == 3


def test_streaming_masker_handles_split_names():
    name = "广州谷雨生物科技集团股份有限公司"
    masker = NameMasker.from_names([name])
    stream = StreamingMasker(masker)
    text = f"前文{name}后文"
    out = "".join(stream.feed(text[index : index + 2]) for index in range(0, len(text), 2))
    out += stream.flush()
    assert "广州" not in out
    assert "谷雨" not in out
    assert out == "前文客户A后文"


def test_log_processor_masks_every_value():
    masker = NameMasker.from_names(["广州谷雨生物科技集团股份有限公司"])
    set_global_masker(masker)
    try:
        record = {
            "event": "agent_tool_failed",
            "error": "客户「广州谷雨生物科技集团股份有限公司」不在你的可见范围内",
            "rows": [{"customer": "广州谷雨生物科技集团股份有限公司", "total": 1}],
        }
        masked = mask_log_event(None, "warning", record)
        rendered = json.dumps(masked, ensure_ascii=False)
        assert "广州谷雨生物科技集团股份有限公司" not in rendered
        assert "客户A" in rendered
        assert masked["rows"][0]["total"] == 1
    finally:
        set_global_masker(None)
