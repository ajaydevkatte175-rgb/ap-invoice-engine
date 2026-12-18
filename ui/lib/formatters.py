"""Shared formatting and visual helper utilities for Streamlit pages."""

from decimal import Decimal
from typing import Any

import streamlit as st


def format_currency(val: Any, currency: str = "USD") -> str:
    """Format numeric values as clean currency strings."""
    if val is None:
        return f"0.00 {currency}"
    try:
        dec = Decimal(str(val))
        return f"{dec:,.2f} {currency}"
    except Exception:
        return f"{val} {currency}"


def render_status_pill(status: str) -> None:
    """Render a colored status pill."""
    status_clean = str(status).lower()
    color_map = {
        "completed": ("#10b981", "#ecfdf5", "✅ Completed"),
        "needs_review": ("#f59e0b", "#fffbeb", "⚠️ Needs Review"),
        "pending_validation": ("#6366f1", "#eef2ff", "⏳ Processing"),
        "void": ("#ef4444", "#fef2f2", "🚫 Void"),
        "draft": ("#64748b", "#f8fafc", "📝 Draft"),
        "issued": ("#3b82f6", "#eff6ff", "📤 Issued"),
        "paid": ("#10b981", "#ecfdf5", "💰 Paid"),
        "cancelled": ("#ef4444", "#fef2f2", "❌ Cancelled"),
    }
    fg, bg, label = color_map.get(status_clean, ("#64748b", "#f8fafc", status.capitalize()))
    st.markdown(
        f"""
        <span style="
            background-color: {bg};
            color: {fg};
            padding: 4px 10px;
            border-radius: 9999px;
            font-size: 0.82rem;
            font-weight: 600;
            border: 1px solid {fg}33;
            display: inline-block;
        ">{label}</span>
        """,
        unsafe_allow_html=True,
    )


def render_confidence_metric(score: Any) -> None:
    """Render confidence percentage badge."""
    if score is None:
        st.write("N/A")
        return
    try:
        val = float(score) * 100
        color = "#10b981" if val >= 85 else "#f59e0b" if val >= 70 else "#ef4444"
        st.markdown(
            f"""
            <span style="
                color: {color};
                font-weight: 700;
                font-size: 0.95rem;
            ">{val:.1f}%</span>
            """,
            unsafe_allow_html=True,
        )
    except Exception:
        st.write(str(score))
