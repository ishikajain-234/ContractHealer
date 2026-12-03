"""ContractHealer: Autonomous Schema-Drift Adapter Dashboard.

Interactive Streamlit interface for inspecting the Dead-Letter Queue (DLQ),
monitoring autonomous LangGraph healing, inspecting synthesized Python adapters,
and simulating upstream schema drift mutations.

Run with:
    streamlit run dashboard.py
"""

import json
import os
from pathlib import Path
import sys
import time
from typing import Any, Optional

# Ensure project root in sys.path
BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import httpx
import pandas as pd
import streamlit as st

from app.config import DEFAULT_HMAC_SECRET
from app.core.adapter_registry import list_adapters as local_list_adapters
from app.core.security import generate_hmac_signature
from app.db.dlq import (
    get_dlq_item as local_get_dlq_item,
    init_db,
    list_dlq_items as local_list_dlq_items,
)
from app.services.alerting import (
    clear_alerts as local_clear_alerts,
    list_alerts as local_list_alerts,
)
from app.services.healer_service import (
    heal_dlq_item as local_heal_dlq_item,
    heal_pending_dlq_items as local_heal_pending_dlq_items,
)
from app.simulator.drift_simulator import (
    DriftType,
    generate_all_drift_examples,
    generate_drifted_payload,
    get_base_payload,
)

# -----------------------------------------------------------------------------
# Configuration & Styling
# -----------------------------------------------------------------------------
st.set_page_config(
    page_title="ContractHealer Dashboard",
    page_icon="🩺",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Initialize database schemas
init_db()

GATEWAY_API_URL = os.getenv("GATEWAY_API_URL", "http://localhost:8000").rstrip("/")


def check_api_status() -> bool:
    """Check if FastAPI gateway server is responding."""
    try:
        r = httpx.get(f"{GATEWAY_API_URL}/health", timeout=1.0)
        return r.status_code == 200
    except Exception:
        return False


IS_BACKEND_ONLINE = check_api_status()


# -----------------------------------------------------------------------------
# Data Access Layer (HTTP API with Local DB Fallback)
# -----------------------------------------------------------------------------
def fetch_dlq(status_filter: Optional[str] = None, limit: int = 100) -> list[dict[str, Any]]:
    if IS_BACKEND_ONLINE:
        try:
            params: dict[str, Any] = {"limit": limit}
            if status_filter and status_filter != "all":
                params["status_filter"] = status_filter
            r = httpx.get(f"{GATEWAY_API_URL}/api/v1/dlq", params=params, timeout=3.0)
            if r.status_code == 200:
                return r.json().get("items", [])
        except Exception:
            pass
    filter_val = None if status_filter == "all" else status_filter
    return local_list_dlq_items(status=filter_val, limit=limit)


def fetch_adapters() -> list[dict[str, Any]]:
    if IS_BACKEND_ONLINE:
        try:
            r = httpx.get(f"{GATEWAY_API_URL}/api/v1/adapters", timeout=3.0)
            if r.status_code == 200:
                return r.json().get("adapters", [])
        except Exception:
            pass
    return local_list_adapters()


def trigger_heal_item(dlq_id: str) -> dict[str, Any]:
    if IS_BACKEND_ONLINE:
        try:
            r = httpx.post(f"{GATEWAY_API_URL}/api/v1/dlq/{dlq_id}/heal", timeout=15.0)
            return r.json()
        except Exception:
            pass
    return local_heal_dlq_item(dlq_id)


def trigger_heal_pending_batch(limit: int = 10) -> dict[str, Any]:
    if IS_BACKEND_ONLINE:
        try:
            r = httpx.post(
                f"{GATEWAY_API_URL}/api/v1/dlq/heal-pending",
                params={"limit": limit},
                timeout=20.0,
            )
            return r.json()
        except Exception:
            pass
    return local_heal_pending_dlq_items(batch_size=limit)


def fetch_alerts(limit: int = 50) -> list[dict[str, Any]]:
    if IS_BACKEND_ONLINE:
        try:
            r = httpx.get(f"{GATEWAY_API_URL}/api/v1/alerts", params={"limit": limit}, timeout=3.0)
            if r.status_code == 200:
                return r.json().get("alerts", [])
        except Exception:
            pass
    return local_list_alerts(limit=limit)


def trigger_clear_alerts() -> None:
    if IS_BACKEND_ONLINE:
        try:
            httpx.delete(f"{GATEWAY_API_URL}/api/v1/alerts", timeout=3.0)
            return
        except Exception:
            pass
    local_clear_alerts()


def send_drifted_webhook(source: str, payload: dict[str, Any]) -> dict[str, Any]:
    body_bytes = json.dumps(payload).encode("utf-8")
    sig = generate_hmac_signature(body_bytes, DEFAULT_HMAC_SECRET)
    headers = {"Content-Type": "application/json", "X-Signature-256": sig}

    if IS_BACKEND_ONLINE:
        try:
            r = httpx.post(
                f"{GATEWAY_API_URL}/api/v1/webhooks/{source}",
                content=body_bytes,
                headers=headers,
                timeout=5.0,
            )
            return {"status_code": r.status_code, "json": r.json()}
        except Exception as e:
            return {"status_code": 500, "json": {"detail": f"Connection error: {e}"}}

    # Fallback in-process
    from fastapi.testclient import TestClient
    from app.main import app

    client = TestClient(app)
    r = client.post(f"/api/v1/webhooks/{source}", content=body_bytes, headers=headers)
    return {"status_code": r.status_code, "json": r.json()}


def format_status_badge(status_str: str) -> str:
    s = (status_str or "").lower()
    if s == "resolved":
        return "🟢 RESOLVED"
    elif s == "pending":
        return "🟡 PENDING"
    elif s == "needs_human_review":
        return "🔴 HUMAN REVIEW"
    elif s == "healing":
        return "🔵 HEALING"
    return s.upper()


# -----------------------------------------------------------------------------
# Sidebar Navigation & Gateway Status
# -----------------------------------------------------------------------------
with st.sidebar:
    st.title("🩺 ContractHealer")
    st.markdown("**Autonomous Schema-Drift Adapter**")
    st.markdown("---")

    # Gateway Connectivity Status
    if IS_BACKEND_ONLINE:
        st.success(f"🟢 Gateway Server: Connected (`{GATEWAY_API_URL}`)")
    else:
        st.info("🟡 Gateway Server: Standalone Mode (Direct SQLite Engine)")

    st.markdown("---")
    if st.button("🔄 Refresh Data", use_container_width=True):
        st.rerun()

    st.markdown("### Batch Operations")
    if st.button("⚡ Heal All Pending Items", type="primary", use_container_width=True):
        with st.spinner("Autonomous agent processing pending DLQ queue..."):
            summary = trigger_heal_pending_batch(limit=10)
            st.session_state["batch_heal_notification"] = summary
            st.rerun()

    st.markdown("---")
    st.caption("ContractHealer v0.1.0 • LangGraph + Pydantic v2")


# -----------------------------------------------------------------------------
# Main Header & Overview Statistics
# -----------------------------------------------------------------------------
st.title("Autonomous Schema-Drift Control Center")
st.markdown(
    "ContractHealer protects backend APIs from third-party schema drift by quarantining drifting webhooks "
    "and autonomously generating, testing, and applying code adapters in an isolated sandbox."
)

all_items = fetch_dlq("all", limit=100)
total_items = len(all_items)
pending_items = [i for i in all_items if i.get("status") == "pending"]
resolved_items = [i for i in all_items if i.get("status") == "resolved"]
review_items = [i for i in all_items if i.get("status") == "needs_human_review"]
cached_adapters = fetch_adapters()

m1, m2, m3, m4, m5 = st.columns(5)
m1.metric("Total DLQ Items", total_items)
m2.metric("Pending Healing", len(pending_items), delta=f"{len(pending_items)} awaiting", delta_color="inverse")
m3.metric("Resolved & Replayed", len(resolved_items), delta=f"{len(resolved_items)} healed", delta_color="normal")
m4.metric("Needs Human Review", len(review_items), delta=f"{len(review_items)} flagged", delta_color="off")
m5.metric("Active Cached Adapters", len(cached_adapters))

st.markdown("---")

# Persistent Batch Notification Banner
if "batch_heal_notification" in st.session_state:
    b_notif = st.session_state["batch_heal_notification"]
    col_bn1, col_bn2 = st.columns([5, 1])
    with col_bn1:
        st.success(
            f"⚡ **Batch Healing Complete**: Processed `{b_notif.get('total_processed', 0)}` items — "
            f"**{b_notif.get('resolved_count', 0)} Resolved & Replayed**, "
            f"**{b_notif.get('needs_human_review_count', 0)} Flagged for Human Review**."
        )
    with col_bn2:
        if st.button("✕ Dismiss", key="dismiss_batch_notif"):
            del st.session_state["batch_heal_notification"]
            st.rerun()

# Persistent Single Item Healing Notification Banner
if "heal_notification" in st.session_state:
    h_notif = st.session_state["heal_notification"]
    col_n1, col_n2 = st.columns([5, 1])
    with col_n1:
        if h_notif["status"] == "resolved":
            st.success(
                f"🎉 **Healing Success**: DLQ item `{h_notif['dlq_id'][:8]}...` ({h_notif['source'].upper()}) "
                f"was **resolved and replayed** with confidence score **{h_notif['confidence']:.2f}**!"
            )
        elif h_notif["status"] == "needs_human_review":
            st.warning(
                f"⚠️ **Human Review Required**: DLQ item `{h_notif['dlq_id'][:8]}...` ({h_notif['source'].upper()}) "
                f"reached maximum retries ({h_notif.get('retries', 3)}) and was flagged for human review."
            )
        else:
            st.info(f"ℹ️ Item `{h_notif['dlq_id'][:8]}...`: {h_notif.get('message')}")
    with col_n2:
        if st.button("✕ Dismiss", key="dismiss_single_notif"):
            del st.session_state["heal_notification"]
            st.rerun()

# -----------------------------------------------------------------------------
# Tabs Interface
# -----------------------------------------------------------------------------
tab_dlq, tab_reasoning, tab_adapters, tab_alerts, tab_simulator = st.tabs([
    "📋 Dead Letter Queue",
    "🧠 Agent Reasoning & Trace",
    "⚡ In-Memory Adapters",
    "🚨 Incidents & Alerts",
    "🧪 Schema Drift Simulator",
])


# =============================================================================
# TAB 1: Dead Letter Queue (DLQ)
# =============================================================================
with tab_dlq:
    st.subheader("Dead-Letter Queue Explorer (Recent Items)")

    col_filter, col_refresh = st.columns([3, 1])
    with col_filter:
        STATUS_MAP = {
            "All Statuses": "all",
            "Pending (🟡)": "pending",
            "Resolved (🟢)": "resolved",
            "Needs Human Review (🔴)": "needs_human_review",
            "Healing (🔵)": "healing",
        }
        selected_label = st.selectbox(
            "Filter by Status (Default: All Recent):",
            options=list(STATUS_MAP.keys()),
            index=0,  # Default to All Statuses!
        )
        selected_status = STATUS_MAP[selected_label]

    with col_refresh:
        st.write("")
        st.write("")
        if st.button("🔄 Refresh DLQ List", use_container_width=True):
            st.rerun()

    filtered_items = fetch_dlq(selected_status, limit=30)

    if not filtered_items:
        st.info(f"No DLQ items found matching filter '{selected_label}'.")
    else:
        table_rows = []
        for it in filtered_items:
            table_rows.append({
                "Status": format_status_badge(it["status"]),
                "Source": it["source"].upper(),
                "ID": it["id"][:8] + "...",
                "Confidence": f"{it['confidence_score']:.2f}" if it.get("confidence_score") is not None else "—",
                "Retries": it.get("retry_count", 0),
                "Created At": it["created_at"][:19].replace("T", " "),
                "Last Updated": it["updated_at"][:19].replace("T", " ") if it.get("updated_at") else "—",
                "_full_id": it["id"],
            })

        df = pd.DataFrame(table_rows)
        st.dataframe(
            df[["Status", "Source", "ID", "Confidence", "Retries", "Created At", "Last Updated"]],
            use_container_width=True,
            hide_index=True,
        )

        st.markdown("---")
        st.markdown("### Item Inspector & Healing Controls")

        # Selectbox default to last touched item if present in session state
        item_options = {
            f"{format_status_badge(it['status'])} | {it['source'].upper()} - {it['id'][:8]}... ({it['created_at'][:19].replace('T', ' ')})": it["id"]
            for it in filtered_items
        }

        default_idx = 0
        preferred_id = st.session_state.get("selected_dlq_id")
        if preferred_id:
            for idx, item_id in enumerate(item_options.values()):
                if item_id == preferred_id:
                    default_idx = idx
                    break

        selected_item_label = st.selectbox(
            "Select an Item to Inspect or Heal:",
            options=list(item_options.keys()),
            index=default_idx,
        )
        target_dlq_id = item_options[selected_item_label]
        st.session_state["selected_dlq_id"] = target_dlq_id

        target_item = local_get_dlq_item(target_dlq_id)
        if target_item:
            # Status Banner
            status_lower = target_item["status"].lower()
            if status_lower == "resolved":
                st.success(
                    f"🟢 **STATUS: RESOLVED** • Replayed Successfully • Confidence: **{target_item.get('confidence_score', 1.0):.2f}** "
                    f"• Retries: {target_item.get('retry_count', 0)}"
                )
            elif status_lower == "pending":
                st.warning(
                    f"🟡 **STATUS: PENDING** • Awaiting Autonomous Agent Healing • "
                    f"Source: `{target_item['source'].upper()}`"
                )
            elif status_lower == "needs_human_review":
                st.error(
                    f"🔴 **STATUS: NEEDS HUMAN REVIEW** • Maximum self-correction retries reached ({target_item.get('retry_count', 3)}) "
                    f"• Quarantined for manual triage"
                )
            else:
                st.info(f"🔵 **STATUS: {target_item['status'].upper()}**")

            c_left, c_right = st.columns([1, 1])
            with c_left:
                st.markdown("**Quarantined Raw Payload:**")
                try:
                    payload_dict = json.loads(target_item["payload"])
                    st.json(payload_dict)
                except Exception:
                    st.text(target_item["payload"])

            with c_right:
                st.markdown("**Validation Error Diagnostic:**")
                st.code(target_item["error_message"], language="text")

                # Action Button
                if target_item["status"] in ["pending", "needs_human_review"]:
                    btn_label = f"⚡ Trigger Autonomous Healing ({target_dlq_id[:8]}...)"
                    if st.button(btn_label, type="primary", use_container_width=True):
                        with st.spinner("Agent running Perceive -> Plan -> Act -> Sandbox -> Reflect loop..."):
                            heal_result = trigger_heal_item(target_dlq_id)
                            st.session_state["heal_notification"] = {
                                "status": heal_result.get("status"),
                                "dlq_id": target_dlq_id,
                                "source": target_item["source"],
                                "replayed": heal_result.get("replayed"),
                                "confidence": heal_result.get("confidence_score", 0.0),
                                "retries": heal_result.get("retry_count", 0),
                            }
                            st.session_state["selected_dlq_id"] = target_dlq_id
                            st.rerun()
                else:
                    st.markdown("✅ **Payload Healed & Replayed**")
                    if target_item.get("adapter_code"):
                        with st.expander("View Generated Adapter Code"):
                            st.code(target_item["adapter_code"], language="python")


# =============================================================================
# TAB 2: Agent Reasoning & Trace Viewer
# =============================================================================
with tab_reasoning:
    st.subheader("LangGraph Autonomous Agent Reasoning Viewer")
    st.markdown("Inspect the step-by-step cognitive cycle: **Perceive $\\rightarrow$ Plan $\\rightarrow$ Act $\\rightarrow$ Sandbox $\\rightarrow$ Reflect**.")

    trace_eligible_items = [i for i in all_items if i.get("status") in ["resolved", "needs_human_review"]]

    if not trace_eligible_items:
        st.info("No healed or attempted DLQ items available yet. Trigger healing on a DLQ item to view its reasoning trace.")
    else:
        trace_dict = {
            f"{format_status_badge(it['status'])} | {it['source'].upper()} - {it['id'][:8]}...": it
            for it in trace_eligible_items
        }

        # Auto-select preferred ID if in trace eligible list
        default_t_idx = 0
        preferred_id = st.session_state.get("selected_dlq_id")
        if preferred_id:
            for idx, item in enumerate(trace_eligible_items):
                if item["id"] == preferred_id:
                    default_t_idx = idx
                    break

        selected_trace_key = st.selectbox(
            "Select Item to View Agent Reasoning Trace:",
            options=list(trace_dict.keys()),
            index=default_t_idx,
        )
        active_item = trace_dict[selected_trace_key]

        # Extract reasoning trace
        trace_data: dict[str, Any] = {}
        if active_item.get("reasoning_trace"):
            try:
                trace_data = json.loads(active_item["reasoning_trace"]) if isinstance(active_item["reasoning_trace"], str) else active_item["reasoning_trace"]
            except Exception:
                trace_data = {}

        # Status & Metric highlights
        col_t1, col_t2, col_t3, col_t4 = st.columns(4)
        col_t1.metric("Final Status", format_status_badge(active_item["status"]))
        col_t2.metric("Confidence Score", f"{active_item.get('confidence_score', 0.0):.2f}" if active_item.get("confidence_score") is not None else "0.00")
        col_t3.metric("Attempts Used", active_item.get("retry_count", 0) + (1 if active_item["status"] == "resolved" else 0))
        col_t4.metric("Webhook Source", active_item["source"].upper())

        # Step 1: Perceive
        with st.expander("👁️ Step 1: Perceive (Schema Difference Detection)", expanded=True):
            struct_perceive = trace_data.get("structured_perceptions", {})
            if struct_perceive:
                p_col1, p_col2 = st.columns(2)
                with p_col1:
                    st.markdown("**Renamed Fields Detected:**")
                    st.json(struct_perceive.get("renamed_fields", []))
                    st.markdown("**Moved / Nested Fields:**")
                    st.json(struct_perceive.get("moved_fields", []))
                with p_col2:
                    st.markdown("**Type Mismatches & Value Constraints:**")
                    st.json(struct_perceive.get("type_mismatches", []))
                    st.markdown("**Nested Structure Changes:**")
                    st.json(struct_perceive.get("nested_structure_changes", []))
            else:
                st.caption("Structured diagnosis recorded during agent execution.")

        # Step 2: Plan
        with st.expander("📋 Step 2: Plan (Actionable Directives)", expanded=True):
            struct_plan = trace_data.get("structured_plan", [])
            if struct_plan:
                for idx, step in enumerate(struct_plan, 1):
                    st.markdown(f"**{idx}. [{step.get('action')}]** `{step.get('instruction')}`")
            else:
                st.caption("Actionable transformation directives formulated by agent.")

        # Step 3: Act
        with st.expander("⚡ Step 3: Act (Synthesized Python Adapter Code)", expanded=True):
            if active_item.get("adapter_code"):
                st.code(active_item["adapter_code"], language="python")
            else:
                st.info("No adapter code was approved for this record.")

        # Step 4 & 5: Sandbox & Reflect
        with st.expander("🛡️ Step 4 & 5: Sandbox Execution & Self-Correction History", expanded=True):
            attempts = trace_data.get("attempts", [])
            if attempts:
                for att in attempts:
                    icon = "✅" if att.get("success") else "❌"
                    st.markdown(f"**{icon} Attempt #{att.get('attempt')}:** Success = `{att.get('success')}`")
                    if att.get("error_message"):
                        st.caption(f"Error Feedback to Agent: `{att.get('error_message')}`")
            else:
                st.write("Executed cleanly in isolated ephemeral subprocess sandbox.")


# =============================================================================
# TAB 3: In-Memory Adapters
# =============================================================================
with tab_adapters:
    st.subheader("In-Memory Schema Adapter Registry")
    st.markdown(
        "Active verified Python adapters cached in memory. When new webhooks arrive with known drift patterns, "
        "the gateway applies these adapters in real time, achieving zero-touch recovery without human intervention."
    )

    adapters = fetch_adapters()

    if not adapters:
        st.info("No adapters cached yet. Once the agent heals a drifted DLQ item, the working adapter is registered here.")
    else:
        for ad in adapters:
            ad_status = ad.get("status", "canary")
            if ad_status == "active":
                status_badge = "🟢 ACTIVE (Production)"
            elif ad_status == "canary":
                status_badge = f"🟡 CANARY ({ad.get('success_count', 0)}/{ad.get('canary_target', 3)} Verified)"
            elif ad_status == "degraded":
                status_badge = "🔴 CIRCUIT BREAKER TRIPPED (Degraded)"
            else:
                status_badge = ad_status.upper()

            with st.container(border=True):
                a_left, a_mid, a_right = st.columns([2, 1, 1])
                with a_left:
                    st.markdown(f"### Source: `{ad['source'].upper()}`")
                    st.markdown(f"**Lifecycle State:** `{status_badge}`")
                    st.markdown(f"**Created At:** {ad['created_at'][:19].replace('T', ' ')}")
                with a_mid:
                    st.metric("Lifecycle Status", ad.get("status", "canary").upper())
                    st.metric("Canary Hits", f"{ad.get('success_count', 0)} / {ad.get('canary_target', 3)}")
                with a_right:
                    st.metric("Confidence Score", f"{ad.get('confidence_score', 1.0):.2f}")
                    st.metric("Live Failures", ad.get("failure_count", 0))

                st.markdown("**Verified Python Adapter Function:**")
                st.code(ad["adapter_code"], language="python")


# =============================================================================
# TAB 4: Incidents & Alerts (Human-in-the-Loop)
# =============================================================================
with tab_alerts:
    st.subheader("Operational Incidents & Human-in-the-Loop Alerts")
    st.markdown(
        "Real-time alerts dispatched when autonomous healing requires human intervention "
        "(e.g., permanently missing required fields) or when a live validation failure trips an adapter's circuit breaker."
    )

    alerts = fetch_alerts(limit=50)

    col_a_stat1, col_a_stat2, col_a_stat3, col_a_btn = st.columns([1, 1, 1, 1])
    crit_count = sum(1 for a in alerts if a.get("severity") == "CRITICAL")
    warn_count = sum(1 for a in alerts if a.get("severity") == "WARNING")
    col_a_stat1.metric("Total Incident Alerts", len(alerts))
    col_a_stat2.metric("Critical (Action Required)", crit_count)
    col_a_stat3.metric("Warnings", warn_count)
    with col_a_btn:
        st.write("")
        if st.button("🗑️ Clear Alerts", key="btn_clear_alerts"):
            trigger_clear_alerts()
            st.rerun()

    if not alerts:
        st.success("✅ No active incidents! All webhook streams are operating cleanly or auto-adapted.")
    else:
        for alt in alerts:
            sev = alt.get("severity", "WARNING")
            icon = "🚨" if sev == "CRITICAL" else ("⚠️" if sev == "WARNING" else "ℹ️")
            with st.container(border=True):
                c_top1, c_top2 = st.columns([3, 1])
                with c_top1:
                    st.markdown(f"### {icon} `{alt.get('event_type')}` — Source: `{alt.get('source', '').upper()}`")
                    st.markdown(f"**Details:** {alt.get('message')}")
                    if alt.get("item_id"):
                        st.markdown(f"**DLQ Record Reference:** `{alt['item_id']}`")
                with c_top2:
                    st.metric("Severity", sev)
                    st.caption(f"Logged: {alt.get('timestamp', '')[:19].replace('T', ' ')}")


# =============================================================================
# TAB 5: Schema Drift Simulator
# =============================================================================
with tab_simulator:
    st.subheader("Upstream Schema Drift Simulator")
    st.markdown("Intentionally synthesize breaking API schema drifts to test ContractHealer's quarantine and healing loop.")

    col_s1, col_s2 = st.columns(2)
    with col_s1:
        sim_source = st.selectbox("Select Target Provider:", options=["shopify", "stripe"], index=0)
    with col_s2:
        drift_options = [d.value for d in DriftType]
        sim_drift = st.selectbox("Select Mutation Type:", options=drift_options, index=0)

    # Generate mutation
    drift_result = generate_drifted_payload(sim_source, sim_drift)

    st.markdown(f"**Mutation Description:** `{drift_result['description']}`")

    c_base, c_mutated = st.columns(2)
    with c_base:
        st.markdown("**Original Valid Baseline:**")
        st.json(drift_result["base_valid_payload"])
    with c_mutated:
        st.markdown(f"**Mutated Drifted Payload ({sim_drift}):**")
        st.json(drift_result["drifted_payload"])

    st.markdown("---")
    send_col, heal_col = st.columns(2)

    with send_col:
        if st.button("🚀 Send Drifted Webhook to Gateway", type="primary", use_container_width=True):
            with st.spinner("Dispatching signed webhook to gateway..."):
                response = send_drifted_webhook(sim_source, drift_result["drifted_payload"])
                code = response["status_code"]
                body = response["json"]

                if code == 200:
                    st.success("✅ Gateway Response: 200 OK (Accepted / Auto-Adapted via Cache!)")
                    st.json(body)
                elif code == 202:
                    st.warning("⚠️ Gateway Response: 202 Accepted (Quarantined to DLQ)")
                    st.markdown(f"**Generated DLQ ID:** `{body.get('dlq_id')}`")
                    st.json(body.get("errors", []))
                    st.session_state["last_sim_dlq_id"] = body.get("dlq_id")
                    st.session_state["selected_dlq_id"] = body.get("dlq_id")
                else:
                    st.error(f"❌ Gateway Error {code}: {body}")

    with heal_col:
        last_id = st.session_state.get("last_sim_dlq_id")
        if last_id:
            if st.button(f"⚡ Heal Quarantined Item ({last_id[:8]}...)", use_container_width=True):
                with st.spinner("Agent is healing quarantined item..."):
                    heal_res = trigger_heal_item(last_id)
                    st.session_state["heal_notification"] = {
                        "status": heal_res.get("status"),
                        "dlq_id": last_id,
                        "source": sim_source,
                        "replayed": heal_res.get("replayed"),
                        "confidence": heal_res.get("confidence_score", 0.0),
                        "retries": heal_res.get("retry_count", 0),
                    }
                    st.session_state["selected_dlq_id"] = last_id
                    st.rerun()
        else:
            st.button("⚡ Heal Quarantined Item", disabled=True, use_container_width=True)
