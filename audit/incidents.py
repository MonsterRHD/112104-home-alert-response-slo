"""同一次呼叫（事件）的认定。

认定依据只有设备登记凭证（同 household）与中心签认的 ``incident_links``：
- ``same`` 把两个上报认成同一事件；
- ``distinct`` 撤销旧的同案关联（以较新的 recorded 为准）；
- 关系按 version 顺序应用，可传递（R01=R02、R02=R03 则同案）；
- 绝不按号码连号或时间相近猜测。

不同家庭的上报永远不会并案；没有关系凭证的上报各自独立成事件。
"""
from __future__ import annotations

from dataclasses import dataclass

from .tables import Materials


class _UnionFind:
    def __init__(self, items):
        self.parent = {item: item for item in items}

    def find(self, item):
        root = item
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[item] != item:
            nxt = self.parent[item]
            self.parent[item] = root
            item = nxt
        return root

    def union(self, left, right):
        self.parent[self.find(left)] = self.find(right)


@dataclass(frozen=True)
class Incident:
    """一次呼叫。identity 取成员上报号的有序拼接，保证可复算。"""

    identity: str
    reports: tuple[str, ...]
    household: str
    applied_versions: tuple[str, ...]
    revoked_versions: tuple[str, ...]


def build_incidents(materials: Materials) -> list[Incident]:
    reports = sorted(materials.calls, key=lambda row: row.report)
    names = [row.report for row in reports]
    household_of = {row.report: _household(materials, row.device) for row in reports}

    # 关系对按 recorded（再按 version）排序，same 先建边，distinct 撤销该对的边。
    edges: dict[frozenset[str], bool] = {}
    applied: dict[str, list[str]] = {}
    revoked: dict[str, list[str]] = {}
    for link in sorted(materials.links, key=lambda r: (r.recorded, r.version)):
        if link.left not in household_of or link.right not in household_of:
            raise ValueError(f"关系凭证引用了未知上报: {link.version}")
        if household_of[link.left] != household_of[link.right]:
            raise ValueError(f"关系凭证跨家庭并案，拒绝执行: {link.version}")
        pair = frozenset((link.left, link.right))
        if link.relation == "same":
            edges[pair] = True
            applied.setdefault(_pair_key(pair), []).append(link.version)
        elif link.relation == "distinct":
            edges[pair] = False
            revoked.setdefault(_pair_key(pair), []).append(link.version)
        else:
            raise ValueError(f"未知关系类型: {link.relation}")

    union = _UnionFind(names)
    for pair, active in edges.items():
        if not active:
            continue
        left, right = tuple(pair)
        union.union(left, right)

    groups: dict[str, list[str]] = {}
    for name in names:
        groups.setdefault(union.find(name), []).append(name)

    incidents = []
    for members in groups.values():
        members = tuple(sorted(members))
        member_set = set(members)
        pair_versions_applied: list[str] = []
        pair_versions_revoked: list[str] = []
        for pair, active in edges.items():
            key = _pair_key(pair)
            if active and pair <= member_set:
                # 生效的同案关系必须两端都在本组内
                pair_versions_applied.extend(applied.get(key, []))
            elif not active and pair & member_set:
                # 被 distinct 撤销的旧关联仍挂到涉及成员的事件上，
                # 使拆案依据在呼叫级轨迹中查得到。
                pair_versions_revoked.extend(revoked.get(key, []))
        household = household_of[members[0]]
        incidents.append(Incident(
            identity="+".join(members),
            reports=members,
            household=household,
            applied_versions=tuple(sorted(pair_versions_applied)),
            revoked_versions=tuple(sorted(pair_versions_revoked)),
        ))
    return sorted(incidents, key=lambda item: item.identity)


def _pair_key(pair: frozenset) -> str:
    return "|".join(sorted(pair))


def _household(materials: Materials, device: str) -> str:
    rows = [row for row in materials.devices if row.device == device]
    if not rows:
        raise ValueError(f"上报引用了未登记设备: {device}")
    households = {row.household for row in rows}
    if len(households) != 1:
        raise ValueError(f"设备 {device} 在登记期内归属多个家庭")
    return next(iter(households))
