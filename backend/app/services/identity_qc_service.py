"""臉部＋服裝一致度品質控制服務（P1-A 自建防崩塌閘門）。"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Callable, Optional, Tuple


@dataclass(frozen=True)
class IdentityResult:
    face_score: float
    costume_score: float
    passed: str  # green / yellow / red
    verdict: str  # PASS / RETRY / BLOCK


class IdentityQcService:
    def __init__(self, scorer: Optional[Callable[[str, str], Tuple[float, float]]] = None) -> None:
        self._scorer = scorer

    def evaluate_identity(
        self,
        reference_image_path: str,
        candidate_image_path: str,
        *,
        face_threshold: float = 0.72,
        costume_threshold: float = 0.68,
        scorer: Optional[Callable[[str, str], Tuple[float, float]]] = None,
    ) -> IdentityResult:
        s = scorer or self._scorer
        face_score = 0.0
        costume_score = 0.0
        if not reference_image_path or not candidate_image_path:
            face_score, costume_score = 0.0, 0.0
        elif s is not None:
            face_score, costume_score = s(reference_image_path, candidate_image_path)
        else:
            face_score, costume_score = self._default_score(reference_image_path, candidate_image_path)

        if face_score >= face_threshold and costume_score >= costume_threshold:
            passed, verdict = "green", "PASS"
        elif face_score >= face_threshold * 0.8 or costume_score >= costume_threshold * 0.8:
            passed, verdict = "yellow", "RETRY"
        else:
            passed, verdict = "red", "BLOCK"

        return IdentityResult(
            face_score=round(face_score, 4),
            costume_score=round(costume_score, 4),
            passed=passed,
            verdict=verdict,
        )

    @staticmethod
    def _default_score(ref_path: str, cand_path: str) -> Tuple[float, float]:
        """純 Python 決定性降級（無 Pillow 時）：依檔案名稱雜湊給分。"""

        def _h(p: str) -> float:
            return int(hashlib.md5(str(p).encode()).hexdigest()[:8], 16) / 0xFFFFFFFF

        rh, ch = _h(ref_path), _h(cand_path)
        same = 1.0 if str(ref_path) == str(cand_path) else 0.0
        face = 0.5 + 0.4 * (same + (1.0 - same) * (1.0 - abs(rh - ch)))
        costume = 0.4 + 0.5 * (same + (1.0 - same) * (1.0 - abs(rh - ch)))
        return (min(1.0, max(0.0, face)), min(1.0, max(0.0, costume)))

    def should_retry(self, attempt: int, max_retries: int = 3,
                     qc_result: Optional[IdentityResult] = None) -> bool:
        """低於門檻且未達上限則觸發重抽；達上限仍失敗則 fail-closed BLOCK。"""
        if qc_result is None or qc_result.verdict == "PASS":
            return False
        return attempt < max_retries

    def needs_reanchor(self, segment_index: int, *,
                       scene_changed: bool = False,
                       reanchor_every_n: int = 4) -> bool:
        """換場或每滿 N 段強制要求切回 multi_reference 定妝圖重錨。"""
        if scene_changed:
            return True
        if reanchor_every_n > 0 and segment_index > 0 and segment_index % reanchor_every_n == 0:
            return True
        return False
