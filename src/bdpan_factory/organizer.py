"""Safe rule-based & AI-assisted organizer with FROZEN/ACTIVE zone enforcement, Dry-Run plans, soft-trash, and rollback."""

from __future__ import annotations

import datetime as dt
import re
import uuid
from typing import Any

from .catalog import CatalogDB
from .config import (
    OrganizeRule,
    ZonePolicy,
    basename_pan_path,
    is_under_path,
    join_pan_path,
    normalize_pan_path,
    parent_pan_path,
)
from .openlist import OpenListClient


class ZoneViolationError(PermissionError):
    """Raised when an operation touches a FROZEN path or a path outside active_paths."""


class SafeOrganizer:
    """Enforces two-phase Dry-Run -> Apply -> Rollback cloud file management."""

    def __init__(self, catalog: CatalogDB, zones: ZonePolicy, rules: list[OrganizeRule]) -> None:
        self.catalog = catalog
        self.zones = zones
        self.rules = rules

    def _validate_action(self, action: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        op = str(action.get("op") or "move").lower()
        src = normalize_pan_path(str(action.get("src") or ""))
        if src == "/":
            return None, "cannot operate on root '/'"

        ok_src, reason_src = self.zones.can_write(src)
        if not ok_src:
            return None, f"source blocked: {src} ({reason_src})"

        if op == "trash":
            today = dt.date.today().isoformat()
            dst = join_pan_path(join_pan_path(self.zones.trash_dir, today), basename_pan_path(src))
        elif op == "rename":
            new_name = str(action.get("new_name") or "").strip()
            if not new_name or "/" in new_name:
                return None, f"invalid new_name for rename: {new_name!r}"
            dst = join_pan_path(parent_pan_path(src), new_name)
        elif op == "move":
            dst_raw = str(action.get("dst") or "").strip()
            if not dst_raw:
                return None, "missing dst for move action"
            dst = normalize_pan_path(dst_raw)
        else:
            return None, f"unsupported op: {op!r} (allowed: move, rename, trash)"

        ok_dst, reason_dst = self.zones.can_write(dst)
        if not ok_dst:
            return None, f"destination blocked: {dst} ({reason_dst})"

        if src == dst:
            return None, "noop: src equals dst"

        existing_dst = self.catalog.get_entry(dst)
        conflict = existing_dst is not None

        return {
            "op": op,
            "src": src,
            "dst": dst,
            "rule": str(action.get("rule") or "manual"),
            "conflict": conflict,
        }, None

    def plan_from_rules(self, target_prefix: str | None = None) -> dict[str, Any]:
        """Evaluate deterministic YAML rules against local SQLite catalog (0 network calls)."""
        candidates: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        seen_srcs: set[str] = set()

        for rule in self.rules:
            rule_src = normalize_pan_path(rule.source_prefix)
            scan_prefix = normalize_pan_path(target_prefix) if target_prefix else rule_src
            if target_prefix and not (is_under_path(scan_prefix, rule_src) or is_under_path(rule_src, scan_prefix)):
                continue
            effective_prefix = scan_prefix if is_under_path(scan_prefix, rule_src) else rule_src

            entries = self.catalog.list_under_prefix(effective_prefix, only_files=True)
            ext_set = {e.lower() if e.startswith(".") else "." + e.lower() for e in rule.extensions}
            regex = re.compile(rule.name_regex, re.IGNORECASE) if rule.name_regex else None
            rule_dst_dir = normalize_pan_path(rule.target_dir)

            for entry in entries:
                if entry.path in seen_srcs:
                    continue
                # Skip files already sitting inside target_dir
                if is_under_path(entry.path, rule_dst_dir):
                    continue
                if ext_set and entry.ext.lower() not in ext_set:
                    continue
                if regex and not regex.search(entry.name):
                    continue
                if rule.min_size_mb is not None and entry.size < int(rule.min_size_mb * 1024 * 1024):
                    continue
                if rule.max_size_mb is not None and entry.size > int(rule.max_size_mb * 1024 * 1024):
                    continue

                raw_act = {
                    "op": "move",
                    "src": entry.path,
                    "dst": join_pan_path(rule_dst_dir, entry.name),
                    "rule": rule.name,
                }
                validated, err = self._validate_action(raw_act)
                if err:
                    rejected.append({**raw_act, "reason": err})
                elif validated:
                    seen_srcs.add(entry.path)
                    candidates.append(validated)

        return self._persist_plan(candidates, rejected, summary=f"rule-based plan ({len(candidates)} actions)")

    def plan_from_spec(self, actions: list[dict[str, Any]], summary: str = "custom plan") -> dict[str, Any]:
        """Validate and persist an explicit list of actions (e.g. proposed by AI)."""
        valid: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        for raw in actions:
            validated, err = self._validate_action(raw)
            if err:
                rejected.append({**raw, "reason": err})
            elif validated:
                valid.append(validated)
        return self._persist_plan(valid, rejected, summary=summary)

    def _persist_plan(
        self,
        actions: list[dict[str, Any]],
        rejected: list[dict[str, Any]],
        summary: str,
    ) -> dict[str, Any]:
        plan_id = f"plan-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        self.catalog.save_plan(plan_id, summary, actions)
        conflicts = [a for a in actions if a.get("conflict")]
        return {
            "plan_id": plan_id,
            "status": "draft",
            "summary": summary,
            "action_count": len(actions),
            "conflict_count": len(conflicts),
            "rejected_count": len(rejected),
            "actions": actions,
            "rejected": rejected,
        }

    def apply_plan(self, plan_id: str, openlist: OpenListClient, skip_conflicts: bool = True) -> dict[str, Any]:
        """Execute a previously generated Dry-Run plan, re-verifying zone safety and logging ops for rollback."""
        plan = self.catalog.get_plan(plan_id)
        if not plan:
            raise ValueError(f"Plan not found: {plan_id}")
        if plan["status"] == "applied":
            raise ValueError(f"Plan {plan_id} has already been applied.")

        executed: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []

        for seq, act in enumerate(plan["actions"], start=1):
            src = normalize_pan_path(act["src"])
            dst = normalize_pan_path(act["dst"])
            op = act["op"]

            # Re-verify safety zones at execution time!
            ok_src, r_src = self.zones.can_write(src)
            ok_dst, r_dst = self.zones.can_write(dst)
            if not ok_src or not ok_dst:
                errors.append({"seq": seq, "src": src, "dst": dst, "error": f"zone blocked: {r_src}; {r_dst}"})
                continue

            if skip_conflicts and act.get("conflict"):
                skipped.append({"seq": seq, "src": src, "dst": dst, "reason": "destination conflict"})
                continue

            try:
                openlist.move_single(src, dst)
                self.catalog.record_op(plan_id, seq, op, src, dst)
                self.catalog.update_entry_path_after_move(src, dst)
                executed.append({"seq": seq, "op": op, "src": src, "dst": dst})
            except Exception as exc:
                errors.append({"seq": seq, "op": op, "src": src, "dst": dst, "error": str(exc)})

        new_status = "applied" if not errors else "partial"
        self.catalog.update_plan_status(plan_id, new_status)
        return {
            "plan_id": plan_id,
            "status": new_status,
            "executed_count": len(executed),
            "skipped_count": len(skipped),
            "error_count": len(errors),
            "executed": executed,
            "skipped": skipped,
            "errors": errors,
        }

    def rollback_plan(self, plan_id: str, openlist: OpenListClient) -> dict[str, Any]:
        """Reverse all recorded operations of plan_id in reverse sequence order."""
        ops = self.catalog.get_ops_for_rollback(plan_id)
        if not ops:
            return {"plan_id": plan_id, "reverted_count": 0, "errors": [], "message": "nothing to rollback"}

        reverted: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for op in ops:
            src = str(op["src_path"])
            dst = str(op["dst_path"])
            try:
                openlist.move_single(dst, src)
                self.catalog.mark_op_reverted(int(op["id"]))
                self.catalog.update_entry_path_after_move(dst, src)
                reverted.append({"seq": op["seq"], "restored_to": src, "from": dst})
            except Exception as exc:
                errors.append({"seq": op["seq"], "dst": dst, "src": src, "error": str(exc)})

        if not errors:
            self.catalog.update_plan_status(plan_id, "rolled_back")
        return {
            "plan_id": plan_id,
            "reverted_count": len(reverted),
            "error_count": len(errors),
            "reverted": reverted,
            "errors": errors,
        }
