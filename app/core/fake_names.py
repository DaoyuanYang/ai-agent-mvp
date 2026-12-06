"""Deterministic, realistic-looking fake customer names.

The platform never exposes real customer names. Instead of numbered aliases
such as ``客户A``, the masker assigns a synthetic company name that looks like
a plausible Chinese enterprise (for example ``星海科技有限公司``).

The pool is generated combinatorially and walked with a full-cycle stride, so
two different indices always receive different names. ``NameMasker`` filters
candidates against the real names it knows about, which also prevents a later
text pass from accidentally re-masking part of a synthetic name.
"""

from __future__ import annotations

import math
from collections.abc import Iterator

CITIES: tuple[str, ...] = (
    "北京",
    "上海",
    "深圳",
    "广州",
    "杭州",
    "成都",
    "南京",
    "苏州",
    "武汉",
    "西安",
    "厦门",
    "青岛",
    "宁波",
    "长沙",
    "合肥",
    "天津",
    "重庆",
    "郑州",
    "济南",
    "福州",
    "无锡",
    "东莞",
    "佛山",
    "珠海",
)

CORES: tuple[str, ...] = (
    "云帆",
    "星海",
    "智联",
    "远景",
    "恒信",
    "瑞达",
    "嘉禾",
    "华创",
    "明德",
    "新程",
    "博远",
    "天成",
    "启明",
    "安泰",
    "汇通",
    "中科",
    "联创",
    "卓越",
    "盛达",
    "宏图",
    "知行",
    "数联",
    "光合",
    "鼎新",
    "远航",
    "锦程",
    "拓维",
    "朗月",
    "川流",
    "春晓",
    "麦田",
    "蓝湾",
    "青禾",
    "赤兔",
    "白鹭",
    "长风",
    "云栖",
    "星河",
    "金石",
    "木棉",
)

SUFFIXES: tuple[str, ...] = (
    "科技有限公司",
    "信息技术有限公司",
    "网络科技有限公司",
    "数据科技有限公司",
    "智能科技有限公司",
    "实业有限公司",
    "集团有限公司",
    "股份有限公司",
    "企业管理有限公司",
    "文化传媒有限公司",
    "供应链管理有限公司",
    "电子商务有限公司",
)

POOL_SIZE = len(CITIES) * len(CORES) * len(SUFFIXES)
# Full-cycle step and starting offset. The step must be coprime with
# POOL_SIZE so every index maps to a distinct pool slot.
STRIDE = 7919
OFFSET = 1237
assert math.gcd(STRIDE, POOL_SIZE) == 1


def fake_name_for_slot(slot: int) -> str:
    """Render one slot of the deterministic fake-company pool."""

    slot %= POOL_SIZE
    city = CITIES[slot % len(CITIES)]
    slot //= len(CITIES)
    core = CORES[slot % len(CORES)]
    slot //= len(CORES)
    suffix = SUFFIXES[slot % len(SUFFIXES)]
    return f"{city}{core}{suffix}"


def iter_fake_names() -> Iterator[str]:
    """Yield every synthetic name in a deterministic, collision-free order."""

    for step in range(POOL_SIZE):
        yield fake_name_for_slot((step * STRIDE + OFFSET) % POOL_SIZE)
