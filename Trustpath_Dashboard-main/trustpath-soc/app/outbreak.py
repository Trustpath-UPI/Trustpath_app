from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import math
from typing import Dict, List, Optional, Tuple
import numpy as np

from app.features import PURPOSE_CATEGORIES


@dataclass
class OutbreakSession:
    txn_ref: str
    user_hash: str
    psp_id: str
    community_id: int
    purpose_chip: Optional[str]
    amount_inr: float
    hour: int
    on_call_unsaved: bool
    screen_share_active: bool
    remote_access_app: bool
    vector: np.ndarray
    ts: datetime
    confirmed_reversal: bool = False


@dataclass
class ActiveOutbreak:
    outbreak_id: str
    centroid: np.ndarray
    size: int
    distinct_users: int
    distinct_banks: int
    has_confirmed_reversal: bool
    scenario_guess: str
    payee_community_id: int
    first_seen: datetime
    last_seen: datetime


def build_pattern_vector(
    purpose_chip: Optional[str],
    community_id: int,
    amount_inr: float,
    on_call_unsaved: bool,
    screen_share_active: bool,
    remote_access_app: bool,
    hour: int,
) -> np.ndarray:
    """
    Section 4 pattern vector:
    purpose one-hot (6) · payee community id (hashed to 16 buckets) ·
    amount bucket (log10, 8) · c1, c4, c5 · hour bucket (6) -> L2-normalised.
    Total dims = 6 + 16 + 8 + 3 + 6 = 39.
    """
    vec = np.zeros(39, dtype=np.float32)
    if purpose_chip in PURPOSE_CATEGORIES:
        vec[PURPOSE_CATEGORIES.index(purpose_chip)] = 1.0

    comm_bucket = int(hashlib.md5(str(community_id).encode()).hexdigest(), 16) % 16
    vec[6 + comm_bucket] = 1.0

    amt_bucket = min(7, max(0, int(math.log10(max(amount_inr, 1.0)))))
    vec[22 + amt_bucket] = 1.0

    vec[30] = 1.0 if on_call_unsaved else 0.0
    vec[31] = 1.0 if screen_share_active else 0.0
    vec[32] = 1.0 if remote_access_app else 0.0

    hour_bucket = min(5, max(0, hour // 4))
    vec[33 + hour_bucket] = 1.0

    norm = float(np.linalg.norm(vec))
    return vec / norm if norm > 0 else vec


def _dbscan_cosine(vectors: np.ndarray, eps: float = 0.15, min_samples: int = 5) -> np.ndarray:
    """Pure-NumPy cosine DBSCAN fallback when sklearn is not installed; uses sklearn if available."""
    try:
        from sklearn.cluster import DBSCAN

        return DBSCAN(eps=eps, min_samples=min_samples, metric="cosine").fit_predict(vectors)
    except ImportError:
        n = len(vectors)
        labels = np.full(n, -1, dtype=int)
        if n < min_samples:
            return labels
        sim = vectors @ vectors.T
        dist = np.clip(1.0 - sim, 0.0, 2.0)
        visited = np.zeros(n, dtype=bool)
        cluster_id = 0
        for i in range(n):
            if visited[i]:
                continue
            visited[i] = True
            neighbors = list(np.where(dist[i] <= eps)[0])
            if len(neighbors) < min_samples:
                continue
            labels[i] = cluster_id
            idx = 0
            while idx < len(neighbors):
                nb = neighbors[idx]
                if not visited[nb]:
                    visited[nb] = True
                    nb_neighbors = list(np.where(dist[nb] <= eps)[0])
                    if len(nb_neighbors) >= min_samples:
                        for cand in nb_neighbors:
                            if cand not in neighbors:
                                neighbors.append(cand)
                if labels[nb] == -1:
                    labels[nb] = cluster_id
                idx += 1
            cluster_id += 1
        return labels


class OutbreakDetector:
    """In-process 60-minute sliding window scam outbreak detector (Section 4)."""

    def __init__(self, window_minutes: int = 60) -> None:
        self.window = timedelta(minutes=window_minutes)
        self.sessions: List[OutbreakSession] = []
        self.active_outbreaks: List[ActiveOutbreak] = []

    def prune(self, now: datetime) -> None:
        cutoff = now - self.window
        self.sessions = [s for s in self.sessions if s.ts >= cutoff]
        self.active_outbreaks = [o for o in self.active_outbreaks if o.last_seen >= cutoff]

    def record_scored_session(
        self,
        txn_ref: str,
        user_hash: str,
        psp_id: str,
        community_id: int,
        purpose_chip: Optional[str],
        amount_inr: float,
        hour: int,
        on_call_unsaved: bool,
        screen_share_active: bool,
        remote_access_app: bool,
        score: int,
        ts: Optional[datetime] = None,
        confirmed_reversal: bool = False,
    ) -> None:
        if score < 30:
            return
        now = ts or datetime.now(timezone.utc)
        self.prune(now)
        vec = build_pattern_vector(
            purpose_chip=purpose_chip,
            community_id=community_id,
            amount_inr=amount_inr,
            on_call_unsaved=on_call_unsaved,
            screen_share_active=screen_share_active,
            remote_access_app=remote_access_app,
            hour=hour,
        )
        self.sessions.append(
            OutbreakSession(
                txn_ref=txn_ref,
                user_hash=user_hash,
                psp_id=psp_id,
                community_id=community_id,
                purpose_chip=purpose_chip,
                amount_inr=amount_inr,
                hour=hour,
                on_call_unsaved=on_call_unsaved,
                screen_share_active=screen_share_active,
                remote_access_app=remote_access_app,
                vector=vec,
                ts=now,
                confirmed_reversal=confirmed_reversal,
            )
        )

    def run_clustering(self, now: Optional[datetime] = None) -> List[ActiveOutbreak]:
        now = now or datetime.now(timezone.utc)
        self.prune(now)
        if len(self.sessions) < 5:
            return self.active_outbreaks

        mat = np.vstack([s.vector for s in self.sessions])
        labels = _dbscan_cosine(mat, eps=0.15, min_samples=5)

        new_outbreaks: List[ActiveOutbreak] = []
        for cid in sorted(set(labels)):
            if cid == -1:
                continue
            members = [s for s, lbl in zip(self.sessions, labels) if lbl == cid]
            users = {m.user_hash for m in members}
            banks = {m.psp_id for m in members}
            has_rev = any(m.confirmed_reversal for m in members)
            if len(members) >= 5 and len(users) >= 5 and (len(banks) >= 2 or has_rev):
                centroid = np.mean([m.vector for m in members], axis=0)
                norm = float(np.linalg.norm(centroid))
                if norm > 0:
                    centroid = centroid / norm
                purposes = [m.purpose_chip or "unknown" for m in members]
                scenario_guess = max(set(purposes), key=purposes.count)
                comm_id = max({m.community_id for m in members}, key=lambda c: sum(1 for m in members if m.community_id == c))
                new_outbreaks.append(
                    ActiveOutbreak(
                        outbreak_id=f"ob_{cid}_{int(now.timestamp())}",
                        centroid=centroid,
                        size=len(members),
                        distinct_users=len(users),
                        distinct_banks=len(banks),
                        has_confirmed_reversal=has_rev,
                        scenario_guess=scenario_guess,
                        payee_community_id=comm_id,
                        first_seen=min(m.ts for m in members),
                        last_seen=max(m.ts for m in members),
                    )
                )

        if new_outbreaks:
            self.active_outbreaks = new_outbreaks
        return self.active_outbreaks

    def max_similarity(
        self,
        purpose_chip: Optional[str],
        community_id: int,
        amount_inr: float,
        on_call_unsaved: bool,
        screen_share_active: bool,
        remote_access_app: bool,
        hour: int,
        now: Optional[datetime] = None,
    ) -> float:
        self.prune(now or datetime.now(timezone.utc))
        if not self.active_outbreaks:
            return 0.0
        vec = build_pattern_vector(
            purpose_chip=purpose_chip,
            community_id=community_id,
            amount_inr=amount_inr,
            on_call_unsaved=on_call_unsaved,
            screen_share_active=screen_share_active,
            remote_access_app=remote_access_app,
            hour=hour,
        )
        sims = [float(np.dot(vec, ob.centroid)) for ob in self.active_outbreaks]
        return max(0.0, max(sims))
