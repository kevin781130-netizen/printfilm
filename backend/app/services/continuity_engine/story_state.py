"""K08-B｜Story 跨集連續性引擎（以 episode_id 為鍵；對接 K02 集數層級；純 stdlib）。

七類檢查（每條皆有 rule_id `story_*`、severity、confidence、evidence）：
1. character_knowledge：角色不得提前知道尚未揭示的秘密（learned_episode < revealed_episode→報）。
2. relationships：同一角色對在同一集有多個不同 status→矛盾必報。
3. timeline_order：時間軸倒序矛盾必報（同集 order 遞減、或後集 order 小於前集）。
4. prev_episode_state：前集結尾（ending）與次集開場（opening）共鑰欄位值不符必報。
5. foreshadowing：未埋設直接標回收（planted=None 而 paid）或重複回收（paid 多次）必報。
6. costume_history：相連記錄造型不同而後者未 declared_change→未聲明換裝必報。
7. prop_ownership：同一唯一道具重疊區間歸屬兩角色必報。

輸入契約（engine 构造）：
    StoryContinuityEngine(episodes={ep_id: {"knowledge": {char: {secret: learned_ep}},
                                            "ending": {...}, "opening": {...}}, ...},
                          story={"secrets": {secret: revealed_ep},
                                 "relationships": {(a,b): [{"status","episode"}]},
                                 "timeline": [{"event_id","episode_id","order"}],
                                 "foreshadowing": [{"foreshadow_id","planted_episode","paid_episode"|"paid_episodes"}],
                                 "costume_history": {char: [{"episode","costume","declared_change"}]},
                                 "prop_ownership": {prop: [{"char_id","episode_from","episode_to"}]}})
episodes 以插入顺序為集數順序（dict 保序）；集 id 建議可排序字串（ep01…）。

輸出：warning dict list——`rule_id`／`layer="story"`／`severity`／`confidence`
（1.0＝事實確定性，非模型分數，≠生成品質）／`evidence`／`episode_id`（主关联集）／
`related_episodes`（排序後关联集 list）。**注意**：story warning 以集為鍵、`shot_ids` 為空
——转接 K08-A ContinuityWarning 属 integration wiring 切片（如實；此處不建 contract 依赖）。
fail-closed：ep_id 空、結構非法型別 → ValueError。
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

_CONFIDENCE_DETERMINISTIC = 1.0


def _require_id(value: Any, name: str) -> str:
    s = str(value or "").strip()
    if not s:
        raise ValueError(f"{name} 必須是非空字串")
    return s


def _warning(rule_id: str, severity: str, evidence: Dict[str, Any],
             episode_id: str = "", related: Sequence[Any] = ()) -> Dict[str, Any]:
    return {"rule_id": rule_id, "layer": "story", "severity": severity,
            "confidence": _CONFIDENCE_DETERMINISTIC, "evidence": evidence,
            "episode_id": episode_id, "related_episodes": sorted({str(r) for r in related}),
            "shot_ids": ()}


class StoryContinuityEngine:
    """Story 跨集連續性引擎（episodes 插入順序＝集數順序）。"""

    def __init__(self, *, episodes: Optional[Mapping[str, Mapping[str, Any]]] = None,
                 story: Optional[Mapping[str, Any]] = None) -> None:
        self._episodes: Dict[str, Dict[str, Any]] = {}
        for ep_id, state in (episodes or {}).items():
            self.add_episode(ep_id, state)
        self._story: Dict[str, Any] = dict(story or {})

    def add_episode(self, episode_id: str, state: Mapping[str, Any]) -> None:
        ep = _require_id(episode_id, "episode_id")
        if not isinstance(state, Mapping):
            raise ValueError(f"episode {ep!r} state 必須是 mapping")
        if ep in self._episodes:
            raise ValueError(f"DUPLICATE_EPISODE: {ep!r}")
        self._episodes[ep] = dict(state)

    @property
    def episode_order(self) -> Tuple[str, ...]:
        return tuple(self._episodes.keys())

    def check_all(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        out += self.check_character_knowledge()
        out += self.check_relationships()
        out += self.check_timeline_order()
        out += self.check_prev_episode_state()
        out += self.check_foreshadowing()
        out += self.check_costume_history()
        out += self.check_prop_ownership()
        return out

    # ---- 1. character_knowledge ----
    def check_character_knowledge(self) -> List[Dict[str, Any]]:
        secrets = self._story.get("secrets") or {}
        out: List[Dict[str, Any]] = []
        for ep_id, state in self._episodes.items():
            for char_id, known in (state.get("knowledge") or {}).items():
                for secret_id, learned_ep in (known or {}).items():
                    revealed = secrets.get(secret_id)
                    if revealed is None:
                        continue   # 秘密尚未定義揭示集→不報（資料不足非矛盾）
                    if int(learned_ep) < int(revealed):
                        out.append(_warning(
                            "story_character_knowledge_early", "P0",
                            {"char_id": str(char_id), "secret_id": str(secret_id),
                             "learned_episode": int(learned_ep), "revealed_episode": int(revealed)},
                            episode_id=ep_id, related=[ep_id, revealed]))
        return out

    # ---- 2. relationships ----
    def check_relationships(self) -> List[Dict[str, Any]]:
        rels = self._story.get("relationships") or {}
        out: List[Dict[str, Any]] = []
        for pair, entries in rels.items():
            by_ep: Dict[str, List[str]] = {}
            for e in entries or []:
                by_ep.setdefault(str(e.get("episode", "")), []).append(str(e.get("status", "")))
            for ep, statuses in by_ep.items():
                if len(set(statuses)) > 1:
                    out.append(_warning(
                        "story_relationship_contradiction", "P1",
                        {"pair": list(pair), "episode": ep, "conflicting_statuses": sorted(set(statuses))},
                        episode_id=ep, related=[ep]))
        return out

    # ---- 3. timeline_order ----
    def check_timeline_order(self) -> List[Dict[str, Any]]:
        # 倒序矛盾以**声明顺序**逐对检查（排序会掩盖声明倒序）：同集 order 递减、
        # 或后集（插入顺序）order 小于前集 → 必报。
        timeline = self._story.get("timeline") or []
        ep_index = {ep: i for i, ep in enumerate(self._episodes)}
        out: List[Dict[str, Any]] = []
        prev: Optional[Tuple[int, int, Dict[str, Any]]] = None
        for ev in timeline:
            ep = str(ev.get("episode_id", ""))
            if ep not in ep_index:
                raise ValueError(f"timeline event {ev.get('event_id')!r} episode_id {ep!r} 未定義")
            cur = (ep_index[ep], int(ev.get("order", 0)), ev)
            if prev is not None:
                (ep_a_i, ord_a, ev_a), (ep_b_i, ord_b, ev_b) = prev, cur
                # K08-C CLAUDE-FIX 必修 3：同集 order 遞減、跨集 order 小於前集、或集順序倒置
                # （後宣告事件属更早集）——一律举報（不再只比對同集/單向）。
                inverted = ((ep_b_i >= ep_a_i and ord_b < ord_a) or (ep_b_i < ep_a_i))
                if inverted:
                    kind = "episode_order_inversion" if ep_b_i < ep_a_i else "order_inversion"
                    out.append(_warning(
                        "story_timeline_order", "P1",
                        {"type": kind,
                         "earlier_event": {"event_id": ev_a.get("event_id"), "episode_id": ev_a.get("episode_id"), "order": ord_a},
                         "later_event": {"event_id": ev_b.get("event_id"), "episode_id": ev_b.get("episode_id"), "order": ord_b}},
                        episode_id=ep,
                        related=[ev_a.get("episode_id"), ev_b.get("episode_id")]))
            prev = cur
        return out

    # ---- 4. prev_episode_state ----
    def check_prev_episode_state(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        order = self.episode_order
        for prev_ep, next_ep in zip(order, order[1:]):
            ending = self._episodes[prev_ep].get("ending") or {}
            opening = self._episodes[next_ep].get("opening") or {}
            shared = sorted(set(ending.keys()) & set(opening.keys()))
            for key in shared:
                if ending[key] != opening[key]:
                    out.append(_warning(
                        "story_prev_episode_state_mismatch", "P1",
                        {"key": key, "prev_ending_value": ending[key], "next_opening_value": opening[key],
                         "prev_episode": prev_ep, "next_episode": next_ep},
                        episode_id=next_ep, related=[prev_ep, next_ep]))
        return out

    # ---- 5. foreshadowing ----
    def check_foreshadowing(self) -> List[Dict[str, Any]]:
        items = self._story.get("foreshadowing") or []
        out: List[Dict[str, Any]] = []
        for item in items:
            fid = str(item.get("foreshadow_id", ""))
            planted = item.get("planted_episode")
            paid = item.get("paid_episode")
            paid_eps = item.get("paid_episodes")
            paid_list = [int(p) for p in paid_eps] if isinstance(paid_eps, (list, tuple)) else \
                ([int(paid)] if paid is not None else [])
            if paid_list and planted is None:
                out.append(_warning(
                    "story_foreshadowing_unplanted", "P1",
                    {"foreshadow_id": fid, "planted_episode": None, "paid_episodes": paid_list},
                    episode_id=str(paid_list[0]), related=paid_list))
            if len(paid_list) > 1:
                out.append(_warning(
                    "story_foreshadowing_repeat", "P1",
                    {"foreshadow_id": fid, "planted_episode": planted, "paid_episodes": paid_list},
                    episode_id=str(paid_list[-1]), related=paid_list))
        return out

    # ---- 6. costume_history ----
    def check_costume_history(self) -> List[Dict[str, Any]]:
        hist = self._story.get("costume_history") or {}
        out: List[Dict[str, Any]] = []
        for char_id, entries in hist.items():
            ordered = sorted(entries or [], key=lambda e: int(e.get("episode", 0)))
            # K08-C CLAUDE-FIX 必修 3：declared_change 若提供必為 bool——"false"/1 一律
            # fail-closed（絕不以 bool("false")==True 當成已聲明換装）。
            for e in ordered:
                if "declared_change" in e and not isinstance(e.get("declared_change"), bool):
                    raise ValueError(
                        f"costume_history {char_id!r} declared_change 必須是 bool"
                        f"（得到 {e.get('declared_change')!r}）；fail-closed")
            for prev, cur in zip(ordered, ordered[1:]):
                if str(prev.get("costume")) != str(cur.get("costume")) and not bool(cur.get("declared_change")):
                    out.append(_warning(
                        "story_costume_undeclared_change", "P2",
                        {"char_id": str(char_id),
                         "previous": {"episode": prev.get("episode"), "costume": prev.get("costume")},
                         "current": {"episode": cur.get("episode"), "costume": cur.get("costume"),
                                     "declared_change": bool(cur.get("declared_change"))}},
                        episode_id=str(cur.get("episode", "")),
                        related=[prev.get("episode"), cur.get("episode")]))
        return out

    # ---- 7. prop_ownership ----
    def check_prop_ownership(self) -> List[Dict[str, Any]]:
        ownership = self._story.get("prop_ownership") or {}
        out: List[Dict[str, Any]] = []
        for prop_id, spans in ownership.items():
            spans = sorted(spans or [], key=lambda s: (int(s.get("episode_from", 0)), int(s.get("episode_to", 0))))
            # K08-C CLAUDE-FIX 必修 3：**兩兩比較所有區間对**（不再只比對相鄰兩筆——
            # 不相鄰重疊如 [(c1,1-5),(c2,2-3),(c3,6-7)] 之 c1/c2 重疊舊版漏報）。
            for i in range(len(spans)):
                for j in range(i + 1, len(spans)):
                    a, b = spans[i], spans[j]
                    overlap = int(a.get("episode_from", 0)) <= int(b.get("episode_to", 0)) and \
                              int(b.get("episode_from", 0)) <= int(a.get("episode_to", 0))
                    if overlap and str(a.get("char_id")) != str(b.get("char_id")):
                        out.append(_warning(
                            "story_prop_ownership_conflict", "P0",
                            {"prop_id": str(prop_id),
                             "owner_a": {"char_id": a.get("char_id"), "from": a.get("episode_from"), "to": a.get("episode_to")},
                             "owner_b": {"char_id": b.get("char_id"), "from": b.get("episode_from"), "to": b.get("episode_to")}},
                            episode_id=str(min(int(a.get("episode_from", 0)), int(b.get("episode_from", 0)))),
                            related=[a.get("episode_from"), b.get("episode_to")]))
        return out


__all__ = ["StoryContinuityEngine"]