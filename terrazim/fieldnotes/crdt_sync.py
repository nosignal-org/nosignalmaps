"""Hybrid append-only signed event log + geo-sharded materialized CRDT view.

Phase F1 engine (zero Loro dependency, zero WASM in viewer/dist/):
- Append-only Ed25519-signed event log keyed by BLAKE3 `event_id`
- Geo-sharded (`geohash4`) replica store with `VersionVector` delta sync
- Pairwise sneakernet & gzipped `.poidelta.json.gz` transport helpers
- StreetComplete-style per-field LWW view ordered by:
  `(trust_tier_rank, author_wot_score, observed_at_clamped, event_id)`
- Recency-weighted consensus for 8/16-sector wind/swell roses & holding ratings
- Quorum rules for `closed` status and high-severity hazard clearing
- Subjective NIP-32 moderation labels scoped to subscribed curator pubkeys
- Shallow snapshot compaction & pre-cutoff offline outbox rebase guard
- `LoroWikiAdapter` protocol stub for Phase F2+ optional native Rust `loro`
"""

from __future__ import annotations

from dataclasses import dataclass, field
import gzip
import json
import math
import time
from typing import Any, Protocol, runtime_checkable

from blake3 import blake3

from terrazim.fieldnotes.schema import (
    HIGH_SEVERITY_HAZARDS,
    HOLDING_SCORE,
    NON_SOLAS_NOTICE,
    SCHEMA_V2,
    TRUST_TIER_RANK,
    encode_geohash,
    evaluate_hazard_staleness,
)
from terrazim.fieldnotes.security import (
    Ed25519Keypair,
    MAX_EVENT_PAYLOAD_BYTES,
    RateLimiter,
    ReplayGuard,
    canonical_json,
    check_event_payload_size,
    clamp_observed_at,
    reject_personal_tracks,
    sign_event,
    validate_safe_markdown,
    verify_event,
)

DEFAULT_ROSE_HALF_LIFE_DAYS = 730.0
DEFAULT_CONDITION_HALF_LIFE_DAYS = 180.0
DEFAULT_HAZARD_HALF_LIFE_DAYS = 30.0
DEFAULT_HOLDING_HALF_LIFE_DAYS = 365.0


@runtime_checkable
class LoroWikiAdapter(Protocol):
    """Phase F2+ hook for optional native Rust `loro` (`geohash4` shards).

    Collaborative rich POI wiki descriptions/trees can be delegated to a native
    Rust/UniFFI `LoroDoc` without bundling any CRDT WASM into `viewer/dist/`.
    """

    def apply_description_update(self, shard: str, poi_id: str, update_bytes: bytes) -> None: ...

    def get_description_text(self, shard: str, poi_id: str) -> str | None: ...

    def export_shallow_snapshot(self, shard: str, cutoff_ts: float) -> bytes: ...


class NullLoroWikiAdapter:
    """Phase F1 no-op adapter keeping zero external CRDT dependencies."""

    def apply_description_update(self, shard: str, poi_id: str, update_bytes: bytes) -> None:
        return None

    def get_description_text(self, shard: str, poi_id: str) -> str | None:
        return None

    def export_shallow_snapshot(self, shard: str, cutoff_ts: float) -> bytes:
        return b""


@dataclass
class VersionVector:
    """Compact causal clock mapping `peer_id -> max_counter`."""

    entries: dict[str, int] = field(default_factory=dict)

    def get(self, peer_id: str) -> int:
        return self.entries.get(peer_id, 0)

    def increment(self, peer_id: str) -> int:
        next_val = self.entries.get(peer_id, 0) + 1
        self.entries[peer_id] = next_val
        return next_val

    def observe(self, peer_id: str, counter: int) -> None:
        if counter > self.entries.get(peer_id, 0):
            self.entries[peer_id] = int(counter)

    def merge(self, other: "VersionVector") -> None:
        for peer, cnt in other.entries.items():
            self.observe(peer, cnt)

    def dominates(self, other: "VersionVector") -> bool:
        """Return True iff every counter in `self` >= corresponding counter in `other`."""
        return all(self.get(peer) >= cnt for peer, cnt in other.entries.items())

    def to_dict(self) -> dict[str, int]:
        return dict(sorted(self.entries.items()))

    @classmethod
    def from_dict(cls, data: dict[str, int] | None) -> "VersionVector":
        if not data:
            return cls()
        return cls({str(k): int(v) for k, v in data.items()})


def _is_after_vv(event: dict[str, Any], since_vv: VersionVector) -> bool:
    peer = event.get("origin_peer")
    cnt = event.get("origin_counter")
    if not isinstance(peer, str) or not isinstance(cnt, int):
        return True
    return cnt > since_vv.get(peer)


def _decay_weight(age_days: float, half_life_days: float) -> float:
    age = max(0.0, age_days)
    return math.exp(-math.log(2.0) * (age / max(1.0, half_life_days)))


def ranking_score(
    *,
    age_days: float,
    half_life_days: float,
    weighted_helpful_votes: float = 0.0,
    author_wot_weight: float = 1.0,
) -> float:
    """Compute local materialized ranking score balancing recency, votes, and WoT."""
    return (
        math.exp(-math.log(2.0) * max(0.0, age_days) / max(1.0, half_life_days))
        * (1.0 + math.log1p(max(0.0, weighted_helpful_votes)))
        * max(0.05, author_wot_weight)
    )


def _event_lww_key(
    event: dict[str, Any],
    *,
    wot_scores: dict[str, float],
) -> tuple[int, float, float, str]:
    tier_rank = TRUST_TIER_RANK.get(str(event.get("trust_tier", "community")), 1)
    wot = float(wot_scores.get(event.get("author_pubkey", ""), 0.0))
    obs = float(event.get("observed_at_clamped", event.get("observed_at", 0.0)))
    return (tier_rank, wot, obs, str(event.get("event_id", "")))


class GeoShardedReplica:
    """Geo-sharded (`geohash4`) replica storing verified immutable signed FieldNotes events."""

    def __init__(
        self,
        peer_id: str,
        *,
        rate_limiter: RateLimiter | None = None,
        max_payload_bytes: int = MAX_EVENT_PAYLOAD_BYTES,
        wiki_adapter: LoroWikiAdapter | None = None,
    ) -> None:
        self.peer_id = peer_id
        self.vv = VersionVector()
        self.shards: dict[str, dict[str, dict[str, Any]]] = {}
        self.events_by_id: dict[str, dict[str, Any]] = {}
        self.replay_guard = ReplayGuard()
        self.rate_limiter = rate_limiter or RateLimiter(
            max_per_author_geohash=200,
            max_per_author_global=1000,
            window_seconds=3600.0,
        )
        self.max_payload_bytes = max_payload_bytes
        self.wiki_adapter = wiki_adapter or NullLoroWikiAdapter()
        self.snapshot_base: dict[str, dict[str, Any]] = {}
        self.snapshot_cutoff_ts: float | None = None
        self.snapshot_id: str | None = None

    def _shard_for_event(self, event: dict[str, Any]) -> str:
        gh = event.get("geohash", "")
        if isinstance(gh, str) and len(gh) >= 4:
            return gh[:4]
        if "lat" in event and "lon" in event:
            return encode_geohash(float(event["lat"]), float(event["lon"]), precision=4)
        return "0000"

    def append_local_event(
        self,
        event: dict[str, Any],
        keypair: Ed25519Keypair,
        *,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Stamp causal coordinates, sign with Ed25519, and ingest locally."""
        payload = dict(event)
        payload.setdefault("schema", SCHEMA_V2)
        if not payload.get("geohash") and "lat" in payload and "lon" in payload:
            payload["geohash"] = encode_geohash(float(payload["lat"]), float(payload["lon"]), precision=7)
        if "poi_id" not in payload:
            payload["poi_id"] = payload.get("id", "")
        payload["origin_peer"] = self.peer_id
        payload["origin_counter"] = self.vv.increment(self.peer_id)
        signed = sign_event(payload, keypair)
        ok, reason = self.ingest_event(signed, local_now_ts=now_ts, enforce_rate_limit=False)
        if not ok:
            raise ValueError(f"local event rejected: {reason}")
        return signed

    def ingest_event(
        self,
        event: dict[str, Any],
        *,
        local_now_ts: float | None = None,
        enforce_rate_limit: bool = True,
    ) -> tuple[bool, str]:
        """Validate, verify, replay-check, rate-limit, clamp skew, and store one signed event."""
        now_ts = time.time() if local_now_ts is None else float(local_now_ts)
        try:
            reject_personal_tracks(event)
            check_event_payload_size(event, max_bytes=self.max_payload_bytes)
        except ValueError as exc:
            return False, str(exc)

        for text_field in ("title", "body_md"):
            if text_field in event and isinstance(event[text_field], str):
                safe, findings = validate_safe_markdown(event[text_field])
                if not safe:
                    return False, f"unsafe_{text_field}:{','.join(findings)}"

        ok, reason = verify_event(event)
        if not ok:
            return False, reason

        event_id = event["event_id"]
        if not self.replay_guard.record(event_id):
            return False, "duplicate_event"

        shard = self._shard_for_event(event)
        if enforce_rate_limit:
            allowed, rl_reason = self.rate_limiter.allow(event["author_pubkey"], shard, now_ts=now_ts)
            if not allowed:
                return False, rl_reason

        clamped_ts, clock_skewed = clamp_observed_at(float(event.get("observed_at", now_ts)), now_ts)
        stored = dict(event)
        stored["observed_at_clamped"] = clamped_ts
        stored["clock_skewed"] = clock_skewed
        stored["ingested_at"] = now_ts

        self.shards.setdefault(shard, {})[event_id] = stored
        self.events_by_id[event_id] = stored
        peer = stored.get("origin_peer")
        cnt = stored.get("origin_counter")
        if isinstance(peer, str) and isinstance(cnt, int):
            self.vv.observe(peer, cnt)
        return True, "clock_skewed" if clock_skewed else "ok"

    def export_delta(
        self,
        since_vv: VersionVector | dict[str, int] | None = None,
        *,
        geohashes: set[str] | None = None,
    ) -> dict[str, Any]:
        """Export events unseen by `since_vv`, optionally filtered to `geohash4` shards."""
        vv = since_vv if isinstance(since_vv, VersionVector) else VersionVector.from_dict(since_vv)
        selected_shards = sorted(
            sh for sh in self.shards if geohashes is None or sh in geohashes
        )
        events: list[dict[str, Any]] = []
        for sh in selected_shards:
            for ev in self.shards[sh].values():
                if _is_after_vv(ev, vv):
                    wire = {
                        k: v
                        for k, v in ev.items()
                        if k not in ("observed_at_clamped", "clock_skewed", "ingested_at")
                    }
                    events.append(wire)
        events.sort(key=lambda e: (e.get("observed_at", 0.0), e["event_id"]))
        return {
            "format": "nosignal.fieldnotes.delta.v1",
            "source_peer": self.peer_id,
            "from_vv": vv.to_dict(),
            "to_vv": self.vv.to_dict(),
            "geohashes": selected_shards,
            "events": events,
            "snapshot_id": self.snapshot_id,
            "snapshot_cutoff_ts": self.snapshot_cutoff_ts,
        }

    def import_delta(
        self,
        delta: dict[str, Any],
        *,
        local_now_ts: float | None = None,
        enforce_rate_limit: bool = True,
    ) -> dict[str, Any]:
        """Import a delta bundle into this replica, tracking skew & outdated snapshot bases."""
        now_ts = time.time() if local_now_ts is None else float(local_now_ts)
        accepted = 0
        duplicates = 0
        rejected: list[str] = []
        clock_skewed = 0
        outdated_base = False

        events = delta.get("events", [])
        if self.snapshot_cutoff_ts is not None:
            for ev in events:
                if float(ev.get("observed_at", now_ts)) <= self.snapshot_cutoff_ts:
                    outdated_base = True
                    break

        for ev in events:
            ok, reason = self.ingest_event(ev, local_now_ts=now_ts, enforce_rate_limit=enforce_rate_limit)
            if ok:
                accepted += 1
                if reason == "clock_skewed":
                    clock_skewed += 1
            elif reason == "duplicate_event":
                duplicates += 1
            else:
                rejected.append(reason)

        result: dict[str, Any] = {
            "accepted": accepted,
            "duplicates": duplicates,
            "rejected": rejected,
            "clock_skewed": clock_skewed,
            "outdated_snapshot_base": outdated_base,
        }
        if outdated_base:
            result["warning"] = "OUTDATED_SNAPSHOT_BASE"
        return result

    def export_delta_gzip_bytes(
        self,
        since_vv: VersionVector | dict[str, int] | None = None,
        *,
        geohashes: set[str] | None = None,
    ) -> bytes:
        """Encode delta bundle as gzipped JSON (`.poidelta.json.gz` sneakernet format)."""
        delta = self.export_delta(since_vv, geohashes=geohashes)
        return gzip.compress(canonical_json(delta), mtime=0)

    def import_delta_gzip_bytes(
        self,
        blob: bytes,
        *,
        local_now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Decode and import a `.poidelta.json.gz` sneakernet bundle."""
        delta = json.loads(gzip.decompress(blob).decode("utf-8"))
        return self.import_delta(delta, local_now_ts=local_now_ts)

    def sync_pair(
        self,
        other: "GeoShardedReplica",
        *,
        local_now_ts: float | None = None,
        geohashes: set[str] | None = None,
    ) -> dict[str, Any]:
        """Perform bidirectional pairwise sneakernet delta sync between two replicas."""
        delta_to_other = self.export_delta(other.vv, geohashes=geohashes)
        delta_to_self = other.export_delta(self.vv, geohashes=geohashes)
        res_other = other.import_delta(delta_to_other, local_now_ts=local_now_ts)
        res_self = self.import_delta(delta_to_self, local_now_ts=local_now_ts)
        return {
            "sent_to_other": len(delta_to_other["events"]),
            "sent_to_self": len(delta_to_self["events"]),
            "other_result": res_other,
            "self_result": res_self,
        }

    # -----------------------------------------------------------------------
    # Materialized StreetComplete-style Per-Field LWW & Consensus View
    # -----------------------------------------------------------------------

    def _collect_mod_labels(
        self,
        *,
        trusted_curators: set[str] | None,
    ) -> tuple[dict[str, set[str]], set[str]]:
        """Collect NIP-32 labels authored only by subscribed `trusted_curators`."""
        curators = trusted_curators or set()
        labels_by_target: dict[str, set[str]] = {}
        hidden_authors: set[str] = set()
        for ev in self.events_by_id.values():
            if ev.get("record_type") != "mod_label":
                continue
            if ev.get("author_pubkey") not in curators:
                continue
            attrs = ev.get("attributes", {})
            label = attrs.get("label") or ev.get("label")
            target = ev.get("target_event_id") or attrs.get("target_event_id")
            if label == "hide_author":
                hidden_peer = attrs.get("author_pubkey") or target
                if isinstance(hidden_peer, str):
                    hidden_authors.add(hidden_peer)
            elif isinstance(target, str) and isinstance(label, str):
                labels_by_target.setdefault(target, set()).add(label)
        return labels_by_target, hidden_authors

    def _all_poi_ids(self) -> set[str]:
        ids = set(self.snapshot_base.keys())
        for ev in self.events_by_id.values():
            pid = ev.get("poi_id")
            if isinstance(pid, str) and pid:
                ids.add(pid)
        return ids

    def materialize_poi(
        self,
        poi_id: str,
        *,
        now_ts: float | None = None,
        trusted_curators: set[str] | None = None,
        wot_scores: dict[str, float] | None = None,
        closed_quorum_k: int = 3,
        hazard_clear_quorum_k: int = 3,
        include_unverified: bool = False,
        rose_half_life_days: float = DEFAULT_ROSE_HALF_LIFE_DAYS,
        holding_half_life_days: float = DEFAULT_HOLDING_HALF_LIFE_DAYS,
    ) -> dict[str, Any]:
        """Materialize a single POI via per-field LWW, consensus roses, quorums, and NIP-32 labels."""
        ts = time.time() if now_ts is None else float(now_ts)
        wot = wot_scores or {}
        curators = trusted_curators or set()
        labels_by_target, hidden_authors = self._collect_mod_labels(trusted_curators=curators)

        base_state = self.snapshot_base.get(poi_id, {})
        fields: dict[str, Any] = dict(base_state.get("fields", {}))
        field_meta: dict[str, tuple[int, float, float, str]] = {
            k: tuple(v) for k, v in base_state.get("field_meta", {}).items()
        }

        poi_events = [
            ev
            for ev in self.events_by_id.values()
            if ev.get("poi_id") == poi_id
        ]

        # Collect helpfulness votes per target event.
        vote_totals: dict[str, float] = {}
        for ev in poi_events:
            if ev.get("record_type") != "vote":
                continue
            author = ev["author_pubkey"]
            if author in hidden_authors:
                continue
            target = ev.get("target_event_id")
            if not target:
                continue
            voter_weight = max(0.0, wot.get(author, 0.0))
            if author in curators or ev.get("trust_tier") in ("official", "curated"):
                voter_weight = max(voter_weight, 1.0)
            if not include_unverified and voter_weight <= 0.0:
                continue
            val = int(ev.get("vote_value", 1))
            vote_totals[target] = vote_totals.get(target, 0.0) + (val * (voter_weight or 0.1))

        # Per-field LWW + consensus collectors
        closed_official = bool(base_state.get("closed_official", False))
        closed_reporters: set[str] = set(base_state.get("closed_reporters", []))
        hazard_clears_official: set[str] = set()
        hazard_clear_reporters: dict[str, set[str]] = {}
        wind_samples: dict[str, list[tuple[float, float, float]]] = {}
        swell_samples: dict[str, list[tuple[float, float, float]]] = {}
        holding_samples: list[tuple[float, float, str, float]] = []
        reviews: list[dict[str, Any]] = []
        hazards: list[dict[str, Any]] = []
        quarantined_count = 0
        moderated_hidden_count = 0

        for ev in sorted(poi_events, key=lambda e: (e.get("observed_at_clamped", e["observed_at"]), e["event_id"])):
            ev_id = ev["event_id"]
            author = ev["author_pubkey"]
            rec_type = ev.get("record_type", "")
            tier = str(ev.get("trust_tier", "community"))
            ev_labels = labels_by_target.get(ev_id, set())

            if rec_type in ("vote", "mod_label"):
                continue
            if author in hidden_authors or "spam" in ev_labels or "vandalism" in ev_labels:
                moderated_hidden_count += 1
                continue
            if not include_unverified and tier == "community" and author not in curators and wot.get(author, 0.0) <= 0.0:
                quarantined_count += 1
                continue

            lww_key = _event_lww_key(ev, wot_scores=wot)
            obs_ts = float(ev.get("observed_at_clamped", ev["observed_at"]))
            age_days = max(0.0, (ts - obs_ts) / 86_400.0)

            # Collect field patches or initial POI attributes (never whole-POI overwrite!)
            patch: dict[str, Any] = {}
            if rec_type == "field_edit" and isinstance(ev.get("field_patch"), dict):
                patch = dict(ev["field_patch"])
            elif rec_type == "poi":
                if ev.get("title"):
                    patch["title"] = ev["title"]
                if isinstance(ev.get("attributes"), dict):
                    patch.update(ev["attributes"])

            for fk, fv in patch.items():
                if fk == "closed":
                    if fv is True:
                        if tier in ("official", "curated") or author in curators:
                            closed_official = True
                        elif wot.get(author, 0.0) > 0.0 or include_unverified:
                            closed_reporters.add(author)
                    elif fv is False and (tier in ("official", "curated") or author in curators):
                        closed_official = False
                        closed_reporters.clear()
                    continue
                prev = field_meta.get(fk)
                if prev is None or lww_key > prev:
                    fields[fk] = fv
                    field_meta[fk] = lww_key

            # Consensus roses & holding from reviews / conditions / pois
            attrs = ev.get("attributes", {}) if isinstance(ev.get("attributes"), dict) else {}
            w_obs = _decay_weight(age_days, rose_half_life_days)
            w_hold = _decay_weight(age_days, holding_half_life_days)
            wot_mult = max(0.25, wot.get(author, 0.5) if tier == "community" else 1.5)

            wind_rose = attrs.get("wind_rose_observed") or (attrs.get("wind_rose") if rec_type == "poi" else None)
            if isinstance(wind_rose, dict):
                for sec, val in wind_rose.items():
                    wind_samples.setdefault(sec, []).append((float(val), w_obs * wot_mult, obs_ts))
            swell_rose = attrs.get("swell_rose_observed") or (attrs.get("swell_rose") if rec_type == "poi" else None)
            if isinstance(swell_rose, dict):
                for sec, val in swell_rose.items():
                    swell_samples.setdefault(sec, []).append((float(val), w_obs * wot_mult, obs_ts))

            holding_obs = attrs.get("holding_observed") or (attrs.get("holding") if rec_type == "poi" else None)
            if isinstance(holding_obs, str) and holding_obs in HOLDING_SCORE:
                holding_samples.append((HOLDING_SCORE[holding_obs], w_hold * wot_mult, holding_obs, obs_ts))

            if rec_type == "review":
                reviews.append(
                    {
                        "event_id": ev_id,
                        "title": ev.get("title", ""),
                        "body_md": ev.get("body_md", ""),
                        "rating": attrs.get("rating"),
                        "author_pubkey": author,
                        "trust_tier": tier,
                        "observed_at": obs_ts,
                        "clock_skewed": bool(ev.get("clock_skewed", False)),
                        "labels": sorted(ev_labels),
                        "helpful_weight": round(vote_totals.get(ev_id, 0.0), 3),
                        "score": round(
                            ranking_score(
                                age_days=age_days,
                                half_life_days=DEFAULT_CONDITION_HALF_LIFE_DAYS,
                                weighted_helpful_votes=vote_totals.get(ev_id, 0.0),
                                author_wot_weight=max(0.5, wot.get(author, 0.5)),
                            ),
                            4,
                        ),
                    }
                )
            elif rec_type == "hazard_clear":
                target = ev.get("target_event_id") or attrs.get("target_event_id")
                if isinstance(target, str):
                    if tier in ("official", "curated") or author in curators:
                        hazard_clears_official.add(target)
                    else:
                        hazard_clear_reporters.setdefault(target, set()).add(author)
            elif rec_type == "hazard":
                hazards.append(ev)

        reviews.sort(key=lambda r: r["score"], reverse=True)

        # Aggregate roses
        wind_consensus = _aggregate_rose(wind_samples)
        swell_consensus = _aggregate_rose(swell_samples)
        holding_consensus = _aggregate_holding(holding_samples)

        # Resolve hazard states with safety rule: never clear danger/critical on 1 community user.
        resolved_hazards: list[dict[str, Any]] = []
        for hz in hazards:
            hz_id = hz["event_id"]
            attrs = hz.get("attributes", {})
            severity = str(attrs.get("severity", "caution"))
            staleness = evaluate_hazard_staleness(hz, ts)
            ev_labels = labels_by_target.get(hz_id, set())
            clear_count = len(hazard_clear_reporters.get(hz_id, set()))
            is_official_clear = (hz_id in hazard_clears_official) or ("cleared" in ev_labels)
            if is_official_clear:
                status = "cleared"
            elif severity in HIGH_SEVERITY_HAZARDS:
                status = "cleared" if clear_count >= hazard_clear_quorum_k else "active"
            else:
                status = "cleared" if clear_count >= hazard_clear_quorum_k else "active"
            resolved_hazards.append(
                {
                    "event_id": hz_id,
                    "title": hz.get("title", ""),
                    "severity": severity,
                    "status": status,
                    "clear_confirmations": clear_count,
                    "staleness": staleness,
                    "notice": NON_SOLAS_NOTICE,
                }
            )

        is_closed = closed_official or (len(closed_reporters) >= closed_quorum_k)
        return {
            "poi_id": poi_id,
            "fields": fields,
            "field_meta": {k: list(v) for k, v in field_meta.items()},
            "closed": is_closed,
            "closed_official": closed_official,
            "closed_reporters": sorted(closed_reporters),
            "closed_quorum_k": closed_quorum_k,
            "wind_rose_consensus": wind_consensus,
            "swell_rose_consensus": swell_consensus,
            "holding_consensus": holding_consensus,
            "reviews": reviews,
            "hazards": resolved_hazards,
            "quarantined_count": quarantined_count,
            "moderated_hidden_count": moderated_hidden_count,
        }

    # -----------------------------------------------------------------------
    # Shallow Snapshot Compaction & Pre-Cutoff Rebase Guard (FN-V07)
    # -----------------------------------------------------------------------

    def export_shallow_snapshot(
        self,
        cutoff_ts: float,
        *,
        wot_scores: dict[str, float] | None = None,
        include_unverified: bool = True,
    ) -> dict[str, Any]:
        """Compact events <= `cutoff_ts` into a shallow snapshot preserving per-field state."""
        poi_states: dict[str, dict[str, Any]] = {}
        pre_events = [
            ev
            for ev in self.events_by_id.values()
            if float(ev.get("observed_at", 0.0)) <= float(cutoff_ts)
        ]
        # Temporarily materialize only pre-cutoff events.
        temp = GeoShardedReplica(f"{self.peer_id}:snap")
        for ev in pre_events:
            temp.ingest_event(ev, local_now_ts=max(float(cutoff_ts), float(ev.get("observed_at", 0.0))), enforce_rate_limit=False)
        for pid in sorted(temp._all_poi_ids()):
            mat = temp.materialize_poi(
                pid,
                now_ts=float(cutoff_ts),
                wot_scores=wot_scores,
                include_unverified=include_unverified,
            )
            poi_states[pid] = {
                "fields": mat["fields"],
                "field_meta": mat["field_meta"],
                "closed_official": mat["closed_official"],
                "closed_reporters": mat["closed_reporters"],
            }
        retained = [
            {
                k: v
                for k, v in ev.items()
                if k not in ("observed_at_clamped", "clock_skewed", "ingested_at")
            }
            for ev in self.events_by_id.values()
            if float(ev.get("observed_at", 0.0)) > float(cutoff_ts)
        ]
        retained.sort(key=lambda e: (e.get("observed_at", 0.0), e["event_id"]))
        snap_body = {
            "format": "nosignal.fieldnotes.shallow_snapshot.v1",
            "cutoff_ts": float(cutoff_ts),
            "covered_vv": self.vv.to_dict(),
            "poi_states": poi_states,
            "retained_events": retained,
        }
        snap_id = blake3(canonical_json(snap_body)).hexdigest()
        snap_body["snapshot_id"] = snap_id
        return snap_body

    @classmethod
    def from_shallow_snapshot(cls, peer_id: str, snapshot: dict[str, Any], *, local_now_ts: float) -> "GeoShardedReplica":
        """Instantiate a replica from a shallow snapshot without pre-cutoff history."""
        rep = cls(peer_id)
        rep.snapshot_base = {k: dict(v) for k, v in snapshot.get("poi_states", {}).items()}
        rep.snapshot_cutoff_ts = float(snapshot["cutoff_ts"])
        rep.snapshot_id = snapshot.get("snapshot_id")
        rep.vv = VersionVector.from_dict(snapshot.get("covered_vv"))
        for ev in snapshot.get("retained_events", []):
            rep.ingest_event(ev, local_now_ts=local_now_ts, enforce_rate_limit=False)
        return rep


def detect_outdated_snapshot_base(snapshot: dict[str, Any], pending_ops: list[dict[str, Any]]) -> bool:
    """Return True if any unsynced local op predates a shallow snapshot's `cutoff_ts`."""
    cutoff = float(snapshot["cutoff_ts"])
    return any(float(op.get("observed_at", cutoff + 1.0)) <= cutoff for op in pending_ops)


def rebase_outbox(
    snapshot: dict[str, Any],
    pending_ops: list[dict[str, Any]],
    *,
    peer_id: str = "rebased-peer",
    local_now_ts: float,
) -> dict[str, Any]:
    """Safely rebase pre-cutoff offline pending ops onto a shallow snapshot with zero lost edits."""
    outdated = detect_outdated_snapshot_base(snapshot, pending_ops)
    rep = GeoShardedReplica.from_shallow_snapshot(peer_id, snapshot, local_now_ts=local_now_ts)
    rebased: list[str] = []
    duplicates: list[str] = []
    rejected: list[str] = []
    for op in sorted(pending_ops, key=lambda e: (float(e.get("observed_at", 0.0)), e.get("event_id", ""))):
        ok, reason = rep.ingest_event(op, local_now_ts=local_now_ts, enforce_rate_limit=False)
        if ok:
            rebased.append(op["event_id"])
        elif reason == "duplicate_event":
            duplicates.append(op["event_id"])
        else:
            rejected.append(f"{op.get('event_id', '?')}:{reason}")
    return {
        "status": "OUTDATED_SNAPSHOT_BASE_REBASED" if outdated else "OK",
        "outdated_snapshot_base": outdated,
        "rebased_count": len(rebased),
        "duplicate_count": len(duplicates),
        "rejected": rejected,
        "lost_count": len(rejected),
        "replica": rep,
    }


def _aggregate_rose(samples: dict[str, list[tuple[float, float, float]]]) -> dict[str, Any]:
    if not samples:
        return {"sectors": {}, "sample_count": 0, "confidence": 0.0}
    sectors: dict[str, float] = {}
    total_samples = 0
    oldest = float("inf")
    newest = 0.0
    for sec, entries in sorted(samples.items()):
        w_sum = sum(w for _, w, _ in entries)
        if w_sum <= 0:
            continue
        v_sum = sum(v * w for v, w, _ in entries)
        sectors[sec] = round(v_sum / w_sum, 4)
        total_samples += len(entries)
        for _, _, ts in entries:
            oldest = min(oldest, ts)
            newest = max(newest, ts)
    avg_per_sector = total_samples / max(1, len(sectors))
    confidence = round(min(1.0, avg_per_sector / 5.0), 3)
    return {
        "sectors": sectors,
        "sample_count": total_samples,
        "confidence": confidence,
        "oldest_ts": oldest if oldest != float("inf") else None,
        "newest_ts": newest if newest > 0 else None,
    }


def _aggregate_holding(samples: list[tuple[float, float, str, float]]) -> dict[str, Any]:
    if not samples:
        return {"score": None, "rating": "unknown", "sample_count": 0, "confidence": 0.0}
    w_sum = sum(w for _, w, _, _ in samples)
    score = sum(s * w for s, w, _, _ in samples) / max(1e-9, w_sum)
    if score >= 0.875:
        rating = "excellent"
    elif score >= 0.625:
        rating = "good"
    elif score >= 0.375:
        rating = "fair"
    elif score >= 0.125:
        rating = "poor"
    else:
        rating = "untenable"
    return {
        "score": round(score, 4),
        "rating": rating,
        "sample_count": len(samples),
        "confidence": round(min(1.0, len(samples) / 5.0), 3),
    }
