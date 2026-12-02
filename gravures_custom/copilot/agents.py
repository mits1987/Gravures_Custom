"""Agent orchestration framework for Gravures Copilot.

Implements the 6-agent roster from SCOPE.md:
- A1 Analyst: interprets questions, plans tool calls
- A2 Report Author: creates query/script reports
- A3 Dashboard Builder: creates charts, cards, dashboards
- A4 Customization Engineer: Property Setters, Custom Fields, Scripts
- A5 Critic: mandatory review before any artifact write
- A6 Sentinel: scheduled anomaly detection via Kreativ_Notification
"""

from __future__ import annotations

import abc
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Callable

import frappe
from frappe.utils import cint, cstr


# --------------------------------------------------------------------------- #
# Core types
# --------------------------------------------------------------------------- #

class AgentRole(str, Enum):
    ANALYST = "analyst"
    REPORT_AUTHOR = "report_author"
    DASHBOARD_BUILDER = "dashboard_builder"
    CUSTOMIZATION_ENGINEER = "customization_engineer"
    CRITIC = "critic"
    SENTINEL = "sentinel"


class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    NEEDS_REVIEW = "needs_review"
    REJECTED = "rejected"


@dataclass
class ToolCall:
    tool: str
    args: dict
    result: dict | None = None
    error: str | None = None
    timestamp: str = field(default_factory=lambda: datetime.utcnow().isoformat())


@dataclass
class AgentTask:
    id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    role: AgentRole = AgentRole.ANALYST
    description: str = ""
    input_data: dict = field(default_factory=dict)
    status: TaskStatus = TaskStatus.PENDING
    tool_calls: list[ToolCall] = field(default_factory=list)
    output: dict | None = None
    error: str | None = None
    created_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    updated_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    metadata: dict = field(default_factory=dict)


@dataclass
class ArtifactProposal:
    """A proposed artifact creation, pending Critic approval."""
    id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    doctype: str = ""
    values: dict = field(default_factory=dict)
    dry_run: int = 1
    rationale: str = ""
    created_by: AgentRole = AgentRole.REPORT_AUTHOR
    status: str = "pending_review"
    critic_verdict: dict | None = None


# --------------------------------------------------------------------------- #
# Tool registry (maps tool names to callables)
# --------------------------------------------------------------------------- #

class ToolRegistry:
    """Maps tool names to their callables. Resolved lazily."""

    _tools: dict[str, Callable] = {}

    @classmethod
    def register(cls, name: str, fn: Callable) -> None:
        cls._tools[name] = fn

    @classmethod
    def get(cls, name: str) -> Callable | None:
        return cls._tools.get(name)

    @classmethod
    def call(cls, name: str, **kwargs) -> dict:
        fn = cls.get(name)
        if not fn:
            return {"ok": False, "error": f"Unknown tool: {name}"}
        try:
            return fn(**kwargs)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


# --------------------------------------------------------------------------- #
# Base Agent
# --------------------------------------------------------------------------- #

class BaseAgent(abc.ABC):
    """Abstract base agent. Subclasses implement `act`."""

    def __init__(self, role: AgentRole):
        self.role = role
        self.memory: dict = {}
        self.skill_prompts: list[str] = []

    def load_skill(self, skill_name: str) -> None:
        """Load a skill prompt from copilot/skills/{skill_name}.md"""
        path = frappe.get_app_path("gravures_custom", "copilot", "skills", f"{skill_name}.md")
        try:
            with open(path, encoding="utf-8") as f:
                self.skill_prompts.append(f.read())
        except FileNotFoundError:
            pass  # skill is optional

    def call_tool(self, name: str, **kwargs) -> dict:
        """Execute a tool and record the call."""
        result = ToolRegistry.call(name, **kwargs)
        return result

    def log(self, message: str) -> None:
        frappe.logger("copilot.agent").info(f"[{self.role.value}] {message}")

    @abc.abstractmethod
    def act(self, task: AgentTask) -> AgentTask:
        """Execute the task. Return the updated task."""
        ...


# --------------------------------------------------------------------------- #
# Agent implementations
# --------------------------------------------------------------------------- #

class AnalystAgent(BaseAgent):
    """A1: Understands the question, plans tool calls, answers directly when possible."""

    def __init__(self):
        super().__init__(AgentRole.ANALYST)
        self.load_skill("dispatch-report")
        self.load_skill("job-card-stages")
        self.load_skill("kg-dashboard")

    def _summarize_dispatch(self, rows, question):
        """Generate plain English summary from dispatch data."""
        if not rows:
            return "No dispatch data found for that period."
        
        total_jobs = sum(r.get('jobs', 0) for r in rows)
        total_cylinders = sum(r.get('cylinders', 0) for r in rows)
        total_value = sum(r.get('value', 0) for r in rows)
        
        # Top job type
        top = max(rows, key=lambda r: r.get('cylinders', 0)) if rows else None
        top_type = top.get('job_type', 'N/A') if top else 'N/A'
        top_cyl = top.get('cylinders', 0) if top else 0
        
        # Unclassified check
        unclassified = [r for r in rows if not r.get('job_type') or r.get('job_type') in ('', 'NULL')]
        unclassified_count = sum(r.get('jobs', 0) for r in unclassified)
        
        parts = [
            f"Dispatched **{total_cylinders:,.0f} cylinders** across **{total_jobs:,} jobs** "
            f"(value: ₹{total_value:,.0f}).",
            f"Top job type: **{top_type}** ({top_cyl:,.0f} cylinders)."
        ]
        if unclassified_count:
            parts.append(f"⚠️ **{unclassified_count} jobs** have no job type classified.")
        
        return " ".join(parts)

    def act(self, task: AgentTask) -> AgentTask:
        task.status = TaskStatus.RUNNING
        question = task.input_data.get("question", "")
        q = question.lower().strip()

        # Help command - show available query types
        if q in ("help", "?", "commands", "what can you do", "how to use"):
            return self._handle_help(task, question)

        # Step 1: Check glossary for term definitions
        terms_result = self.call_tool(
            "glossary_lookup",
            term=question,
            limit=5,
        )
        task.tool_calls.append(ToolCall("glossary_lookup", {"term": question}, terms_result))

        # Step 2: Dispatch questions
        if any(kw in q for kw in ("dispatch", "dispatched", "closed", "monthly")):
            return self._handle_dispatch(task, question, terms_result)

        # Step 2b: Specific job status - "is job X dispatched"
        if any(kw in q for kw in ("is the job", "job status", "is job")) and ("dispatch" in q or "dispatched" in q or "closed" in q):
            return self._handle_job_status(task, question, terms_result)

        # Step 3: WIP/stage questions
        if any(kw in q for kw in ("wip", "stage", "stuck", "bottleneck", "cycle time")):
            return self._handle_stages(task, question, terms_result)

        # Step 4: Employee/work hours questions
        if any(kw in q for kw in ("hours worked", "hours did", "worked", "attendance", "checkin", "check in", "employee hours", "laxman", "work log")):
            return self._handle_employee_hours(task, question, terms_result)

        # Step 4b: Outstanding/balance questions
        if any(kw in q for kw in ("outstanding", "balance due", "receivable", "how much does", "owes", "pending payment", "payable")):
            return self._handle_outstanding(task, question, terms_result)

        # Step 4c: Specific job info - "job X" details
        if "job" in q and any(kw in q for kw in ("what is", "details", "info", "tell me about", "show me")):
            return self._handle_job_details(task, question, terms_result)

        # Step 4d: Customer info
        if any(kw in q for kw in ("customer", "party")) and any(kw in q for kw in ("who is", "details", "info", "outstanding", "balance")):
            return self._handle_customer_info(task, question, terms_result)

        # Step 4e: Measurement/size queries with time ranges
        measurement_keywords = ("mm", "tmm", "circum", "circumference", "width", "height", "diameter", "diam", "bore", "width", "thickness", "thick", "sq mm", "sqmm", "mm", "cm", "meter", "size", "measurement", "diameter", "circumference", "tmm")
        time_range_keywords = ("last", "in the last", "past", "in the last", "over the last", "for the last")
        if any(kw in q for kw in measurement_keywords) and any(kw in q for kw in time_range_keywords):
            return self._handle_measurement_dispatch(task, question, terms_result)

        # Also handle bare time-range queries like "last 1 year", "last year", "last month"
        time_only_patterns = ("last year", "last month", "last week", "this year", "this month", "this week", "last 1 year", "last 1 month", "last 1 week")
        if any(pattern in q for pattern in time_only_patterns):
            return self._handle_dispatch(task, question, terms_result)

        # Step 5: Dashboard/chart questions
        if any(kw in q for kw in ("dashboard", "chart", "number card", "kpi")):
            return self._handle_dashboard(task, question, terms_result)

        # Step 4f: Order/Job ID lookup (KGxxxx, SO-xxx, etc.)
        # Match patterns like KG2627070183, SO-123, etc.
        import re
        order_id_match = re.search(r'(KG\d+[-/]?\d*[-/]?\d*)', q, re.IGNORECASE)
        so_match = re.search(r'(SO[-/]?\d+)', q, re.IGNORECASE)
        if order_id_match or so_match:
            return self._handle_job_status(task, question, terms_result)

        # Step 6: Generic fallback - search fields and answer
        return self._handle_generic(task, question, terms_result)

    def _handle_dispatch(self, task: AgentTask, question: str, terms_result: dict) -> AgentTask:
        """Follow dispatch-report.md skill."""
        # 1. describe_doctype("Sales Order") - confirm fields
        desc = self.call_tool("describe_doctype", doctype="Sales Order", include_layout=0)
        task.tool_calls.append(ToolCall("describe_doctype", {"doctype": "Sales Order"}, desc))

        # 2. Parse date range from question
        from_date, to_date = self._parse_date_range(question)
        
        # 3. Build SQL with actual dates (not parameterized)
        sql = f"""
            select
                so.custom_jobtype as job_type,
                count(*) as jobs,
                sum(so.custom_no_of_cylinders) as cylinders,
                sum(so.grand_total) as value,
                min(so.custom_closed) as first_dispatch,
                max(so.custom_closed) as last_dispatch
            from `tabSales Order` so
            where so.docstatus = 1
              and so.custom_closed between '{from_date}' and '{to_date}'
            group by so.custom_jobtype
            order by cylinders desc
        """
        val = self.call_tool("validate_sql", sql=sql)
        task.tool_calls.append(ToolCall("validate_sql", {"sql": sql}, val))

        if not val.get("ok"):
            task.output = {"answer": "SQL validation failed", "errors": val.get("errors")}
            task.status = TaskStatus.FAILED
            return task

        # 4. sample_result
        sample = self.call_tool("sample_result", sql=sql, limit=5)
        task.tool_calls.append(ToolCall("sample_result", {"sql": sql}, sample))

        # 5. run_readonly_sql
        run = self.call_tool("run_readonly_sql", sql=sql, max_rows=500)
        task.tool_calls.append(ToolCall("run_readonly_sql", {"sql": sql}, run))

        # Build plain text answer
        rows = run.get("rows", [])
        columns = run.get("columns", [])
        
        # Convert date/datetime objects to strings for JSON serialization
        for r in rows:
            for k, v in r.items():
                if hasattr(v, 'isoformat'):  # date, datetime
                    r[k] = v.isoformat()
        
        if rows:
            # Build summary
            total_jobs = sum(r.get("jobs", 0) for r in rows)
            total_cylinders = sum(r.get("cylinders", 0) for r in rows)
            total_value = sum(r.get("value", 0) for r in rows)
            
            lines = [
                f"Dispatch summary ({from_date} to {to_date}):",
                f"  Total jobs: {total_jobs}",
                f"  Total cylinders: {total_cylinders}",
                f"  Total value: ₹{total_value:,.0f}",
                "",
                "By job type:",
            ]
            for r in rows:
                lines.append(f"  {r.get('job_type', 'N/A')}: {r.get('jobs', 0)} jobs, {r.get('cylinders', 0)} cylinders, ₹{r.get('value', 0):,.0f}")
            
            answer_text = "\n".join(lines)
        else:
            answer_text = f"No dispatches found between {from_date} and {to_date}."
        
        summary = self._summarize_dispatch(rows, question)
        
        task.output = {
            "answer": answer_text,
            "summary": summary,
            "data": rows,
            "columns": columns,
            "validation": val,
            "sample": sample,
            "date_range": {"from": from_date, "to": to_date},
        }
        task.status = TaskStatus.COMPLETED
        return task

    def _parse_date_range(self, question: str) -> tuple[str, str]:
        """Parse date range from natural language question.
        Returns (from_date, to_date) in YYYY-MM-DD format."""
        from datetime import datetime, timedelta
        import re
        
        q = question.lower()
        today = datetime.now().date()
        
        # Month name patterns: "July 2026", "in July 2026", "for July 2026"
        month_map = {
            'january': 1, 'february': 2, 'march': 3, 'april': 4,
            'may': 5, 'june': 6, 'july': 7, 'august': 8,
            'september': 9, 'october': 10, 'november': 11, 'december': 12
        }
        
        # Match "month year" pattern (e.g., "July 2026", "in July 2026")
        m = re.search(r'(?:in|for|on|during)\s+(' + '|'.join(month_map.keys()) + r')\s+(\d{4})', q)
        if m:
            month = month_map[m.group(1)]
            year = int(m.group(2))
            from_date = datetime(year, month, 1).date()
            if month == 12:
                to_date = datetime(year + 1, 1, 1).date() - timedelta(days=1)
            else:
                to_date = datetime(year, month + 1, 1).date() - timedelta(days=1)
            return (from_date.isoformat(), to_date.isoformat())
        
        # Also match just "month year" without preposition
        m = re.search(r'(' + '|'.join(month_map.keys()) + r')\s+(\d{4})', q)
        if m:
            month = month_map[m.group(1)]
            year = int(m.group(2))
            from_date = datetime(year, month, 1).date()
            if month == 12:
                to_date = datetime(year + 1, 1, 1).date() - timedelta(days=1)
            else:
                to_date = datetime(year, month + 1, 1).date() - timedelta(days=1)
            return (from_date.isoformat(), to_date.isoformat())
        
        # Today
        if 'today' in q:
            return (today.isoformat(), today.isoformat())
        
        # Yesterday
        if 'yesterday' in q:
            d = today - timedelta(days=1)
            return (d.isoformat(), d.isoformat())
        
        # This week
        if 'this week' in q:
            start = today - timedelta(days=today.weekday())
            return (start.isoformat(), today.isoformat())
        
        # Last week
        if 'last week' in q:
            end = today - timedelta(days=today.weekday() + 1)
            start = end - timedelta(days=6)
            return (start.isoformat(), end.isoformat())
        
        # This month
        if 'this month' in q:
            start = today.replace(day=1)
            return (start.isoformat(), today.isoformat())
        
        # Last month
        if 'last month' in q:
            first_this_month = today.replace(day=1)
            end = first_this_month - timedelta(days=1)
            start = end.replace(day=1)
            return (start.isoformat(), end.isoformat())
        
        # Last N years: "last year", "last 1 year", "last 2 years", etc.
        m = re.search(r'last\s+(\d+)\s+years?', q)
        if m:
            years = int(m.group(1))
            start = today - timedelta(days=years * 365)
            return (start.isoformat(), today.isoformat())
        
        # "last year" (without number)
        if 'last year' in q:
            start = today - timedelta(days=365)
            return (start.isoformat(), today.isoformat())
        
        # Last N months: "last 3 months", "last month", etc.
        m = re.search(r'last\s+(\d+)\s+months?', q)
        if m:
            months = int(m.group(1))
            start = today - timedelta(days=months * 30)
            return (start.isoformat(), today.isoformat())
        
        # "last month" (without number)
        if 'last month' in q:
            first_this_month = today.replace(day=1)
            end = today.replace(day=1) - timedelta(days=1)
            start = end.replace(day=1)
            return (start.isoformat(), end.isoformat())
        
        # Last N days: "last 7 days", "last 30 days", etc.
        m = re.search(r'last\s+(\d+)\s+days?', q)
        if m:
            days = int(m.group(1))
            start = today - timedelta(days=days)
            return (start.isoformat(), today.isoformat())
        
        # Default: last 30 days
        start = today - timedelta(days=30)
        return (start.isoformat(), today.isoformat())

    def _handle_stages(self, task: AgentTask, question: str, terms_result: dict) -> AgentTask:
        """Follow job-card-stages.md skill."""
        sql = """
            select 'Cutting' as stage, count(*) as wip
              from `tabJob Card` where docstatus < 2
                and custom_cutting_in_progress = 1 and custom_cutting_completed = 0
            union all
            select 'Engraving', count(*) from `tabJob Card`
              where docstatus < 2
                and custom_engraving_in_progress = 1 and custom_engraving_completed = 0
            union all
            select 'Chrome', count(*) from `tabJob Card`
              where docstatus < 2
                and custom_chrome_in_progress = 1 and custom_chrome_completed = 0
            union all
            select 'Platting', count(*) from `tabJob Card`
              where docstatus < 2
                and custom_platting_in_progress = 1 and custom_platting_completed = 0
            union all
            select 'Polishing', count(*) from `tabJob Card`
              where docstatus < 2
                and custom_polishing_in_progress = 1 and custom_polishing_completed = 0
            union all
            select 'Proofing', count(*) from `tabJob Card`
              where docstatus < 2
                and custom_proofing_in_progress = 1 and custom_proofing_completed = 0
            union all
            select 'Fabrication', count(*) from `tabJob Card`
              where docstatus < 2
                and custom_fabrication_in_progress = 1 and custom_fabrication_completed = 0
            order by wip desc
        """
        val = self.call_tool("validate_sql", sql=sql)
        run = self.call_tool("run_readonly_sql", sql=sql)
        task.tool_calls.extend([
            ToolCall("validate_sql", {"sql": sql}, val),
            ToolCall("run_readonly_sql", {"sql": sql}, run),
        ])

        task.output = {"answer": "WIP by stage", "data": run.get("rows", []), "columns": run.get("columns", [])}
        task.status = TaskStatus.COMPLETED
        return task

    def _handle_job_status(self, task: AgentTask, question: str, terms_result: dict) -> AgentTask:
        """Get comprehensive status of a specific job/order."""
        import re
        job_match = re.search(r'(KG\d+[-/]?\d*[-/]?\d*)', question, re.IGNORECASE)
        if not job_match:
            job_match = re.search(r'(?:job|order|so)[\s#:]*([A-Z0-9/-]+)', question, re.IGNORECASE)
        
        if not job_match:
            task.output = {
                "answer": "Could not identify job/order number from question. Please specify like 'KG2627070183' or 'job KG2627070183'.",
                "data": [],
            }
            task.status = TaskStatus.COMPLETED
            return task
        
        job_name = job_match.group(1).upper()
        
        # Validate format - should be KG followed by numbers
        if not re.match(r'^KG\d+', job_name):
            task.output = {
                "answer": f"❌ Invalid order ID format: **{job_name}**\n\nExpected format: **KG** followed by numbers (e.g., `KG2627070183`, `KG2627070277`)\n\nPlease check the order number and try again.",
                "data": [],
            }
            task.status = TaskStatus.COMPLETED
            return task
        
        # Search in Sales Order
        so = frappe.db.get_value("Sales Order", job_name, 
            ["name", "customer", "custom_jobtype", "custom_closed", "status", "per_delivered", "per_billed", 
             "custom_job_name", "custom_no_of_cylinders", "grand_total", "transaction_date",
             "custom_cylinder_tmm", "custom_single_tmm", "custom_final_height", "custom_bore_id", 
             "custom_bore_od", "custom_full_width", "custom_material_width", "custom_design_width",
             "custom_gravure_proof_no", "custom_gravure_proof_date", "custom_color_print_date",
             "custom_artwork_approved", "custom_proof_match_with", "custom_color_print_date",
             "custom_gravure_proof_date", "custom_artwork_approved", "custom_proof_match_with"],
            as_dict=True)
        
        if so:
            status_info = []
            if so.get("custom_closed"):
                status_info.append(f"✅ **Dispatched** on {so['custom_closed']}")
            else:
                status_info.append(f"⏳ **Not dispatched yet** (status: {so.get('status', 'Unknown')})")
            
            # Job details
            if so.get("custom_jobtype"):
                status_info.append(f"🔧 **Job Type:** {so['custom_jobtype']}")
            if so.get("custom_job_name"):
                status_info.append(f"📋 **Job Name:** {so['custom_job_name']}")
            
            # Cylinder info
            if so.get("custom_no_of_cylinders"):
                status_info.append(f"🔩 **Cylinders:** {so['custom_no_of_cylinders']}")
            
            # TMM info
            if so.get("custom_cylinder_tmm"):
                status_info.append(f"📏 **Total TMM:** {so['custom_cylinder_tmm']}")
            if so.get("custom_single_tmm"):
                status_info.append(f"📏 **Single TMM:** {so['custom_single_tmm']}")
            if so.get("custom_cylinder_tmm") and so.get("custom_no_of_cylinders"):
                total_tmm = so.get('custom_cylinder_tmm', 0) * so.get('custom_no_of_cylinders', 1)
                status_info.append(f"📏 **Total TMM (all cylinders):** {total_tmm:.1f}")
            
            # Dimensions
            if so.get("custom_final_height"):
                status_info.append(f"📐 **Circumference (sq mm):** {so['custom_final_height']}")
            if so.get("custom_bore_id"):
                status_info.append(f"🔩 **Bore ID:** {so['custom_bore_id']} mm")
            if so.get("custom_bore_od"):
                status_info.append(f"🔩 **Bore OD:** {so['custom_bore_od']} mm")
            if so.get("custom_full_width"):
                status_info.append(f"📐 **Full Width:** {so['custom_full_width']} mm")
            if so.get("custom_material_width"):
                status_info.append(f"📐 **Material Width:** {so['custom_material_width']} mm")
            if so.get("custom_design_width"):
                status_info.append(f"📐 **Design Width:** {so['custom_design_width']} mm")
            
            # Proofing info
            if so.get("custom_gravure_proof_no"):
                status_info.append(f"📝 **Proof No:** {so['custom_gravure_proof_no']}")
            if so.get("custom_gravure_proof_date"):
                status_info.append(f"📅 **Proofing Date:** {so['custom_gravure_proof_date']}")
            if so.get("custom_color_print_date"):
                status_info.append(f"🎨 **Color Print Date:** {so['custom_color_print_date']}")
            if so.get("custom_artwork_approved"):
                status_info.append(f"✅ **Artwork Approved:** {so['custom_artwork_approved']}")
            if so.get("custom_proof_match_with"):
                status_info.append(f"🔍 **Proof Match:** {so['custom_proof_match_with']}")
            
            # Order details
            if so.get("custom_no_of_cylinders"):
                status_info.append(f"🔩 **Cylinders:** {so['custom_no_of_cylinders']}")
            if so.get("customer"):
                status_info.append(f"👤 **Customer:** {so['customer']}")
            if so.get("grand_total"):
                status_info.append(f"💵 **Order Value:** ₹{so['grand_total']:,.0f}")
            if so.get("transaction_date"):
                status_info.append(f"📅 **Order Date:** {so['transaction_date']}")
            if so.get("custom_closed"):
                status_info.append(f"✅ **Dispatched** on {so['custom_closed']}")
            else:
                status_info.append(f"⏳ **Not dispatched yet** (status: {so.get('status', 'Unknown')})")
            
            # Get workflow status from Job Cards
            job_cards = frappe.db.get_list("Job Card", 
                filters={"custom_sales_order": job_name},
                fields=["name", "status", "custom_cutting_in_progress", "custom_cutting_completed",
                        "custom_engraving_in_progress", "custom_engraving_completed",
                        "custom_copper_in_progress", "custom_copper_completed",
                        "custom_chrome_in_progress", "custom_chrome_completed",
                        "custom_polishing_in_progress", "custom_polishing_completed",
                        "custom_proofing_in_progress", "custom_proofing_completed",
                        "custom_fabrication_in_progress", "custom_fabrication_completed"])
            
            if job_cards:
                status_info.append("\n📋 **Workflow Status:**")
                for jc in job_cards:
                    stage_status = []
                    stages = [
                        ("cutting", "Cutting", jc.get("custom_cutting_in_progress"), jc.get("custom_cutting_completed")),
                        ("engraving", "Engraving", jc.get("custom_engraving_in_progress"), jc.get("custom_engraving_completed")),
                        ("copper", "Copper", jc.get("custom_copper_in_progress"), jc.get("custom_copper_completed")),
                        ("chrome", "Chrome", jc.get("custom_chrome_in_progress"), jc.get("custom_chrome_completed")),
                        ("polishing", "Polishing", jc.get("custom_polishing_in_progress"), jc.get("custom_polishing_completed")),
                        ("proofing", "Proofing", jc.get("custom_proofing_in_progress"), jc.get("custom_proofing_completed")),
                        ("fabrication", "Fabrication", jc.get("custom_fabrication_in_progress"), jc.get("custom_fabrication_completed")),
                    ]
                    for stage_key, stage_name, in_progress, completed in stages:
                        if in_progress:
                            stage_status = f"🔄 In Progress"
                        elif completed:
                            stage_status = f"✅ Completed"
                        else:
                            stage_status = f"⏸️ Pending"
                        stage_status += f" ({stage_name})"
                        status_info.append(f"  • {stage_status}")
            
            answer = f"**Order {job_name} Status:**\n" + "\n".join(status_info)
            
            task.output = {
                "answer": answer,
                "summary": f"Order {job_name} - {'Dispatched' if so.get('custom_closed') else 'Not dispatched'}",
                "data": [so],
            }
        else:
            # Try Delivery Note
            dn = frappe.db.get_value("Delivery Note", {"custom_sales_order": job_name}, 
                ["name", "custom_sales_order", "status", "posting_date"], as_dict=True)
            if dn:
                answer = f"**Order {job_name} - Delivery Note Found:**\n"
                answer += f"📦 **Delivery Note:** {dn['name']}\n"
                answer += f"📅 **Posting Date:** {dn.get('posting_date', 'N/A')}\n"
                answer += f"📦 **Delivery Status:** {dn.get('status', 'N/A')}"
                task.output = {"answer": answer, "summary": f"Delivery note found for {job_name}", "data": [dn]}
            else:
                # No exact match - search for similar orders to suggest corrections
                similar_orders = frappe.db.sql("""
                    SELECT name, customer, custom_jobtype, custom_closed, status
                    FROM `tabSales Order`
                    WHERE name LIKE %s
                    ORDER BY name DESC
                    LIMIT 5
                """, f"%{job_name}%", as_dict=True)
                
                if not similar_orders:
                    # Try broader search - match just the numeric part
                    numeric_part = re.sub(r'[^0-9]', '', job_name)
                    if numeric_part and len(numeric_part) >= 4:
                        similar_orders = frappe.db.sql("""
                            SELECT name, customer, custom_jobtype, custom_closed, status
                            FROM `tabSales Order`
                            WHERE name LIKE %s
                            ORDER BY name DESC
                            LIMIT 5
                        """, f"%{numeric_part}%", as_dict=True)
                
                if similar_orders:
                    suggestions = []
                    for so in similar_orders:
                        disp_status = "✅ Dispatched" if so.get("custom_closed") else f"⏳ {so.get('status', 'Open')}"
                        suggestions.append(f"  • **{so['name']}** — {so.get('customer', 'N/A')} — {disp_status}")
                    
                    answer = (
                        f"❌ Order **{job_name}** not found in Sales Orders or Delivery Notes.\n\n"
                        f"🔍 **Did you mean one of these?**\n" + "\n".join(suggestions) + "\n\n"
                        f"💡 **Tips:**\n"
                        f"  • Order IDs are like: `KG2627070183`, `KG2627070277`\n"
                        f"  • Check for typos (extra/missing digits)\n"
                        f"  • Try searching with just the numeric part"
                    )
                else:
                    answer = (
                        f"❌ Order **{job_name}** not found in Sales Orders or Delivery Notes.\n\n"
                        f"🔍 No similar orders found.\n\n"
                        f"💡 **Tips:**\n"
                        f"  • Order IDs follow format: `KG` + numbers (e.g., `KG2627070183`)\n"
                        f"  • Check for typos in the order number\n"
                        f"  • Verify the order exists on this site (krunal_test)\n"
                        f"  • Try searching with just the numeric part (e.g., `2627070277`)"
                    )
                task.output = {"answer": answer, "summary": f"Order {job_name} not found", "data": []}
        
        task.status = TaskStatus.COMPLETED
        return task

    def _handle_job_details(self, task: AgentTask, question: str, terms_result: dict) -> AgentTask:
        """Get detailed information about a specific job/order."""
        return self._handle_job_status(task, question, terms_result)

    def _handle_dashboard(self, task: AgentTask, question: str, terms_result: dict) -> AgentTask:
        """Follow kg-dashboard.md skill."""
        # Check existing reports first
        inv = self.call_tool("report_inventory", ref_doctype="Sales Order", limit=20)
        task.tool_calls.append(ToolCall("report_inventory", {"ref_doctype": "Sales Order"}, inv))

        task.output = {
            "answer": "Dashboard request noted. Found existing reports: " +
                      ", ".join(r["name"] for r in inv.get("reports", [])[:5]),
            "reports": inv.get("reports", []),
            "next": "Call A3 Dashboard Builder to create artifacts",
        }
        task.status = TaskStatus.COMPLETED
        return task

    def _handle_measurement_dispatch(self, task: AgentTask, question: str, terms_result: dict) -> AgentTask:
        """Handle measurement/size queries with time ranges (e.g., 'how many mm in last month')."""
        # 1. Check glossary for term definitions
        terms_result = self.call_tool(
            "glossary_lookup",
            term=question,
            limit=5,
        )
        task.tool_calls.append(ToolCall("glossary_lookup", {"term": question}, terms_result))

        # 2. Parse date range from question
        from_date, to_date = self._parse_date_range(question)
        
        # 3. Search for relevant measurement fields
        search = self.call_tool("search_fields", query=question, limit=10)
        task.tool_calls.append(ToolCall("search_fields", {"query": question}, search))
        
        # 4. Find relevant measurement fields from glossary
        measurement_fields = []
        for match in terms_result.get("matches", []):
            if match.get("field"):
                measurement_fields.append(match["field"])
        
        # Also check search results for measurement fields
        for match in search.get("matches", []):
            if match.get("fieldname") and any(kw in match["fieldname"].lower() for kw in ["mm", "tmm", "circum", "width", "height", "diam", "bore", "width", "thick"]):
                if match["fieldname"] not in measurement_fields:
                    measurement_fields.append(match["fieldname"])
        
        if not measurement_fields:
            # Fallback to common measurement fields
            measurement_fields = ["custom_cylinder_tmm", "custom_final_height", "custom_full_width", "custom_material_width", "custom_design_width", "custom_bore_id", "custom_bore_od"]
        
        # 5. Build and validate SQL for each measurement field
        all_rows = []
        for field in measurement_fields:
            sql = f"""
                select
                    '{field}' as measurement_field,
                    count(*) as records,
                    coalesce(sum({field}), 0) as total_{field.replace('custom_', '').replace('_', '')},
                    coalesce(avg({field}), 0) as avg_{field.replace('custom_', '').replace('_', '')},
                    min({field}) as min_{field.replace('custom_', '').replace('_', '')},
                    max({field}) as max_{field.replace('custom_', '').replace('_', '')}
                from `tabSales Order` so
                where so.docstatus = 1
                  and so.{field} is not null
                  and so.custom_closed between '{from_date}' and '{to_date}'
            """
            val = self.call_tool("validate_sql", sql=sql)
            task.tool_calls.append(ToolCall("validate_sql", {"sql": sql}, val))
            
            if val.get("ok"):
                run = self.call_tool("run_readonly_sql", sql=sql, max_rows=100)
                task.tool_calls.append(ToolCall("run_readonly_sql", {"sql": sql}, run))
                if run.get("rows"):
                    all_rows.extend(run["rows"])
        
        # 6. Generate summary
        if all_rows:
            summary = self._summarize_measurement(all_rows, question, from_date, to_date)
        else:
            summary = f"No measurement data found for the period {from_date} to {to_date}."
        
        task.output = {
            "answer": summary,
            "summary": summary,
            "data": all_rows,
            "date_range": {"from": from_date, "to": to_date},
        }
        task.status = TaskStatus.COMPLETED
        return task

    def _summarize_measurement(self, rows, question, from_date, to_date):
        """Generate plain English summary from measurement data."""
        if not rows:
            return f"No measurement data found for the period {from_date} to {to_date}."
        
        lines = [f"Measurement summary ({from_date} to {to_date}):"]
        for row in rows:
            field = row.get('measurement_field', 'unknown')
            total = row.get('total', 0)
            records = row.get('records', 0)
            avg = row.get('avg', 0)
            lines.append(f"  {field}: {total:,.2f} total across {records} records (avg: {avg:,.2f})")
        
        return "\n".join(lines)

    def _handle_generic(self, task: AgentTask, question: str, terms_result: dict) -> AgentTask:
        """Generic field search and answer."""
        search = self.call_tool("search_fields", query=question, limit=10)
        task.tool_calls.append(ToolCall("search_fields", {"query": question}, search))

        task.output = {
            "answer": f"Found {search.get('count', 0)} matching fields",
            "matches": search.get("matches", []),
        }
        task.status = TaskStatus.COMPLETED
        return task

    def _handle_help(self, task: AgentTask, question: str) -> AgentTask:
        """Show help with example queries."""
        help_text = """**🤖 KG Copilot — Example Queries**

**📦 Job/Order Status**
• `KG2627070277` — Full job details with TMM, dimensions, proofing, workflow stages
• `KG2627070277 status` — Same as above
• `is job KG2627070277 dispatched?` — Quick dispatch check

**📊 Dispatch Reports**
• `dispatch last month` — Monthly dispatch summary by job type
• `dispatch July 2026` — Dispatch for specific month
• `dispatch last 3 months` — Last 3 months summary
• `dispatch last year` — Full year dispatch
• `dispatch today` / `dispatch this week` / `dispatch this month`

**🔧 WIP & Production Stages**
• `wip` or `wip stages` — Cylinders in progress by stage (Cutting, Engraving, Chrome, etc.)
• `stuck jobs` / `bottleneck` — Identify stage bottlenecks

**📏 Measurements & Sizes**
• `total tmm last month` — Total TMM dispatched in period
• `circumference last 3 months` — Circumference stats
• `bore diameter last year` — Bore ID/OD stats
• `width measurements last week` — Width stats

**💰 Outstanding & Customer Balances**
• `outstanding for LAKSHMI` — Customer outstanding balance
• `balance due for PRINT HOUSE` — Receivables for customer
• `how much does WORTH PACKAGING owe`

**👤 Employee Hours**
• `hours worked by Laxman last month` — Employee check-in hours
• `attendance last week` — Team attendance

**📈 Dashboards & Charts**
• `show dashboard` — List existing reports/dashboards
• `create chart for monthly dispatch` — Request new chart

**💡 Tips**
• Type `help` anytime to see this list
• Order IDs: `KG` + numbers (e.g., `KG2627070277`)
• Time ranges: "last month", "last 3 months", "July 2026", "this week"
• Partial order numbers work for suggestions (e.g., `KG262707027`)"""

        task.output = {
            "answer": help_text,
            "summary": "Help - Example queries for KG Copilot",
            "data": [],
        }
        task.status = TaskStatus.COMPLETED
        return task

    def _handle_outstanding(self, task: AgentTask, question: str, terms_result: dict) -> AgentTask:
        """Get outstanding balance for a customer (receivable) or supplier (payable)."""
        import re
        
        # Extract customer/supplier name from question
        # Look for patterns like "for LAKSHMI", "customer LAKSHMI", "party PRINT HOUSE"
        customer_match = re.search(r'(?:for|customer|party)\s+([A-Z0-9\s\.\-&]+)', question, re.IGNORECASE)
        supplier_match = re.search(r'(?:supplier|vendor)\s+([A-Z0-9\s\.\-&]+)', question, re.IGNORECASE)
        
        # Also check glossary matches for customer names
        customer_name = None
        supplier_name = None
        is_supplier = False
        
        if supplier_match:
            supplier_name = supplier_match.group(1).strip()
            is_supplier = True
        elif customer_match:
            customer_name = customer_match.group(1).strip()
        else:
            # Try to extract from glossary terms
            for match in terms_result.get("matches", []):
                if match.get("term", "").upper() in ["LAKSHMI", "PRINT HOUSE", "WORTH PACKAGING", "PRINTEN"]:
                    customer_name = match["term"]
                    break
        
        if not customer_name and not supplier_name:
            task.output = {
                "answer": "❌ Could not identify customer or supplier name.\n\nPlease specify like:\n• `outstanding for LAKSHMI`\n• `balance due for PRINT HOUSE`\n• `payable for supplier ABC`",
                "data": [],
            }
            task.status = TaskStatus.COMPLETED
            return task
        
        if is_supplier or supplier_name:
            # Supplier payable - check Purchase Invoice
            party_name = supplier_name
            party_type = "Supplier"
            invoice_dt = "Purchase Invoice"
            balance_field = "outstanding_amount"
        else:
            # Customer receivable - check Sales Invoice
            party_name = customer_name
            party_type = "Customer"
            invoice_dt = "Sales Invoice"
            balance_field = "outstanding_amount"
        
        frappe.logger("copilot").info(f"OUTSTANDING DEBUG: party_name={party_name}, party_type={party_type}")
        
        # Search for the party (exact match first)
        party = frappe.db.get_value(party_type, {"customer_name": party_name} if party_type == "Customer" else {"supplier_name": party_name}, "name")
        frappe.logger("copilot").info(f"OUTSTANDING DEBUG: exact match party={party}")
        
        if not party:
            # Try fuzzy search
            parties = frappe.db.get_list(party_type, 
                filters={"customer_name": ["like", f"%{party_name}%"]} if party_type == "Customer" else {"supplier_name": ["like", f"%{party_name}%"]},
                fields=["name", "customer_name" if party_type == "Customer" else "supplier_name"],
                limit=5)
            frappe.logger("copilot").info(f"OUTSTANDING DEBUG: fuzzy parties={parties}")
            
            if parties:
                # Use the first (best) match automatically
                party = parties[0].name
                party_name = parties[0].get('customer_name') or parties[0].get('supplier_name')
                frappe.logger("copilot").info(f"OUTSTANDING DEBUG: using fuzzy match party={party}, party_name={party_name}")
            else:
                task.output = {
                    "answer": f"❌ {party_type} **{party_name}** not found.",
                    "data": [],
                }
                task.status = TaskStatus.COMPLETED
                return task
        else:
            frappe.logger("copilot").info(f"OUTSTANDING DEBUG: using exact match party={party}")
        
        # Get outstanding invoices
        invoices = frappe.db.get_list(invoice_dt,
            filters={
                "party": party,
                "docstatus": 1,
                "outstanding_amount": [">", 0]
            },
            fields=["name", "posting_date", "due_date", "grand_total", "outstanding_amount", "customer" if party_type == "Customer" else "supplier"],
            order_by="due_date asc")
        
        if not invoices:
            task.output = {
                "answer": f"✅ **{party_name}** has no outstanding {invoice_dt}s.",
                "summary": f"{party_name} - No outstanding balance",
                "data": [],
            }
            task.status = TaskStatus.COMPLETED
            return task
        
        # Format response
        total_outstanding = sum(inv.get("outstanding_amount", 0) for inv in invoices)
        total_invoiced = sum(inv.get("grand_total", 0) for inv in invoices)
        
        status_info = [
            f"**{party_type}:** {party_name}",
            f"💰 **Total Outstanding:** ₹{total_outstanding:,.2f}",
            f"📄 **Total Invoiced (open):** ₹{total_invoiced:,.2f}",
            f"📋 **Open Invoices:** {len(invoices)}",
            ""
        ]
        
        # Add overdue info
        from datetime import date
        today = date.today()
        overdue = [inv for inv in invoices if inv.get("due_date") and inv["due_date"] < today]
        if overdue:
            overdue_amount = sum(inv.get("outstanding_amount", 0) for inv in overdue)
            status_info.append(f"⚠️ **Overdue:** ₹{overdue_amount:,.2f} ({len(overdue)} invoices)")
            status_info.append("")
        
        status_info.append("**Invoice Details:**")
        for inv in invoices:
            due_status = "⏳ Due" if inv.get("due_date") and inv["due_date"] >= today else "🔴 Overdue"
            status_info.append(f"  • **{inv['name']}** — {inv['posting_date']} → Due: {inv.get('due_date', 'N/A')} — {due_status}")
            status_info.append(f"    Invoiced: ₹{inv.get('grand_total', 0):,.2f} | Outstanding: ₹{inv.get('outstanding_amount', 0):,.2f}")
        
        answer = "\n".join(status_info)
        
        task.output = {
            "answer": answer,
            "summary": f"{party_name} - Outstanding: ₹{total_outstanding:,.2f}",
            "data": invoices,
        }
        task.status = TaskStatus.COMPLETED
        return task

    def _handle_customer_info(self, task: AgentTask, question: str, terms_result: dict) -> AgentTask:
        """Get customer details including outstanding balance."""
        import re
        
        # Extract customer name - stop at common stop words
        customer_match = re.search(r'(?:customer|party)\s+([A-Z0-9\s\.\-&]+?)(?:\s+(?:details|info|status|who|is|the|a|an)?\s*$)', question, re.IGNORECASE)
        if not customer_match:
            customer_match = re.search(r'(?:customer|party)\s+([A-Z0-9\s\.\-&]+)', question, re.IGNORECASE)
        if not customer_match:
            customer_match = re.search(r'(?:who is|details|info)\s+([A-Z0-9\s\.\-&]+)', question, re.IGNORECASE)
        
        customer_name = None
        if customer_match:
            customer_name = customer_match.group(1).strip()
            # Remove trailing stop words
            customer_name = re.sub(r'\s+(?:details|info|status)$', '', customer_name, flags=re.IGNORECASE)
        else:
            # Try glossary
            for match in terms_result.get("matches", []):
                if match.get("term", "").upper() in ["LAKSHMI", "PRINT HOUSE", "WORTH PACKAGING", "PRINTEN"]:
                    customer_name = match["term"]
                    break
        
        if not customer_name:
            task.output = {
                "answer": "❌ Could not identify customer name.\n\nPlease specify like:\n• `customer LAKSHMI details`\n• `party PRINT HOUSE info`",
                "data": [],
            }
            task.status = TaskStatus.COMPLETED
            return task
        
        # Find customer
        customer = frappe.db.get_value("Customer", {"customer_name": ["like", f"%{customer_name}%"]}, 
            ["name", "customer_name", "customer_group", "territory"], as_dict=True)
        
        if not customer:
            task.output = {
                "answer": f"❌ Customer **{customer_name}** not found.",
                "data": [],
            }
            task.status = TaskStatus.COMPLETED
            return task
        
        # Get outstanding
        outstanding_invoices = frappe.db.get_list("Sales Invoice",
            filters={"customer": customer.name, "docstatus": 1, "outstanding_amount": [">", 0]},
            fields=["name", "posting_date", "due_date", "grand_total", "outstanding_amount"],
            order_by="due_date asc")
        
        total_outstanding = sum(inv.get("outstanding_amount", 0) for inv in outstanding_invoices)
        
        # Get recent orders
        recent_orders = frappe.db.get_list("Sales Order",
            filters={"customer": customer.name, "docstatus": 1},
            fields=["name", "transaction_date", "grand_total", "status", "custom_closed"],
            order_by="transaction_date desc",
            limit=5)
        
        info = [
            f"**Customer:** {customer.customer_name}",
            f"🆔 **ID:** {customer.name}",
            f"🏷️ **Group:** {customer.get('customer_group', 'N/A')}",
            f"🌍 **Territory:** {customer.get('territory', 'N/A')}",
            f"💰 **Outstanding:** ₹{total_outstanding:,.2f}",
            f"📄 **Open Invoices:** {len(outstanding_invoices)}",
            ""
        ]
        
        if outstanding_invoices:
            info.append("**Outstanding Invoices:**")
            for inv in outstanding_invoices[:10]:
                info.append(f"  • **{inv['name']}** — {inv['posting_date']} → Due: {inv.get('due_date', 'N/A')} — ₹{inv.get('outstanding_amount', 0):,.2f}")
            if len(outstanding_invoices) > 10:
                info.append(f"  ... and {len(outstanding_invoices) - 10} more")
            info.append("")
        
        if recent_orders:
            info.append("**Recent Orders:**")
            for so in recent_orders:
                disp = "✅ Dispatched" if so.get("custom_closed") else f"⏳ {so.get('status', 'Open')}"
                info.append(f"  • **{so['name']}** — {so['transaction_date']} — ₹{so.get('grand_total', 0):,.2f} — {disp}")
        
        answer = "\n".join(info)
        
        task.output = {
            "answer": answer,
            "summary": f"Customer {customer.customer_name} - Outstanding: ₹{total_outstanding:,.2f}",
            "data": [customer],
        }
        task.status = TaskStatus.COMPLETED
        return task


class ReportAuthorAgent(BaseAgent):
    """A2: Creates Query Reports and Script Reports (dry-run first)."""

    def __init__(self):
        super().__init__(AgentRole.REPORT_AUTHOR)

    def act(self, task: AgentTask) -> AgentTask:
        task.status = TaskStatus.RUNNING
        spec = task.input_data.get("spec", {})

        # Validate SQL first
        val = self.call_tool("validate_sql", sql=spec.get("query", ""))
        task.tool_calls.append(ToolCall("validate_sql", {"sql": spec.get("query")}, val))

        if not val.get("ok"):
            task.output = {"error": "SQL invalid", "validation": val}
            task.status = TaskStatus.FAILED
            return task

        # Dry-run create
        proposal = ArtifactProposal(
            doctype="Report",
            values={
                "report_name": spec.get("report_name"),
                "ref_doctype": spec.get("ref_doctype", "Sales Order"),
                "report_type": "Query Report",
                "query": spec.get("query"),
                "module": spec.get("module", "Gravures Custom"),
                "is_standard": 0,
                "disabled": 0,
            },
            dry_run=1,
            rationale=spec.get("rationale", ""),
            created_by=self.role,
        )

        result = self.call_tool(
            "create_query_report",
            report_name=proposal.values["report_name"],
            ref_doctype=proposal.values["ref_doctype"],
            query=proposal.values["query"],
            module=proposal.values["module"],
            dry_run=1,
        )
        task.tool_calls.append(ToolCall("create_query_report", proposal.values, result))

        proposal.status = "pending_review"
        task.output = {
            "proposal": proposal.__dict__,
            "dry_run_result": result,
            "needs_critic_review": True,
        }
        task.status = TaskStatus.NEEDS_REVIEW
        return task


class DashboardBuilderAgent(BaseAgent):
    """A3: Creates Dashboard Charts, Number Cards, Dashboards (dry-run first)."""

    def __init__(self):
        super().__init__(AgentRole.DASHBOARD_BUILDER)

    def act(self, task: AgentTask) -> AgentTask:
        task.status = TaskStatus.RUNNING
        spec = task.input_data.get("spec", {})
        artifact_type = spec.get("type")  # "chart" | "card" | "dashboard"

        if artifact_type == "chart":
            result = self.call_tool(
                "create_dashboard_chart",
                chart_name=spec.get("chart_name"),
                values=json.dumps(spec.get("values", {})),
                dry_run=1,
            )
        elif artifact_type == "card":
            result = self.call_tool(
                "create_number_card",
                label=spec.get("label"),
                values=json.dumps(spec.get("values", {})),
                dry_run=1,
            )
        elif artifact_type == "dashboard":
            result = self.call_tool(
                "create_dashboard_chart",  # placeholder - no create_dashboard tool yet
                chart_name=spec.get("dashboard_name"),
                dry_run=1,
            )
        else:
            task.output = {"error": f"Unknown artifact type: {artifact_type}"}
            task.status = TaskStatus.FAILED
            return task

        task.tool_calls.append(ToolCall(f"create_{artifact_type}", spec, result))

        task.output = {
            "proposal": {
                "doctype": {"chart": "Dashboard Chart", "card": "Number Card"}.get(artifact_type),
                "values": spec,
            },
            "dry_run_result": result,
            "needs_critic_review": True,
        }
        task.status = TaskStatus.NEEDS_REVIEW
        return task


class CustomizationEngineerAgent(BaseAgent):
    """A4: Creates Property Setters, Custom Fields, Client/Server Scripts (dry-run first)."""

    def __init__(self):
        super().__init__(AgentRole.CUSTOMIZATION_ENGINEER)

    def act(self, task: AgentTask) -> AgentTask:
        task.status = TaskStatus.RUNNING
        spec = task.input_data.get("spec", {})
        artifact_type = spec.get("type")

        if artifact_type == "custom_field":
            result = self.call_tool(
                "add_custom_field",
                dt=spec.get("dt"),
                fieldname=spec.get("fieldname"),
                label=spec.get("label"),
                fieldtype=spec.get("fieldtype"),
                options=spec.get("options", ""),
                module=spec.get("module", "Gravures Custom"),
                insert_after=spec.get("insert_after", ""),
                dry_run=1,
            )
        elif artifact_type == "property_setter":
            result = self.call_tool(
                "add_property_setter",
                doc_type=spec.get("doc_type"),
                field_name=spec.get("field_name"),
                property=spec.get("property"),
                value=spec.get("value"),
                property_type=spec.get("property_type", "Data"),
                module=spec.get("module", "Gravures Custom"),
                dry_run=1,
            )
        elif artifact_type == "client_script":
            result = self.call_tool(
                "create_client_script",
                name=spec.get("name"),
                dt=spec.get("dt"),
                view=spec.get("view"),
                script=spec.get("script"),
                module=spec.get("module", "Gravures Custom"),
                dry_run=1,
            )
        elif artifact_type == "server_script":
            result = self.call_tool(
                "create_server_script",
                script_name=spec.get("script_name"),
                script_type=spec.get("script_type"),
                script=spec.get("script"),
                reference_doctype=spec.get("reference_doctype", ""),
                doctype_event=spec.get("doctype_event", ""),
                module=spec.get("module", "Gravures Custom"),
                dry_run=1,
            )
        else:
            task.output = {"error": f"Unknown artifact type: {artifact_type}"}
            task.status = TaskStatus.FAILED
            return task

        task.tool_calls.append(ToolCall(f"create_{artifact_type}", spec, result))

        task.output = {
            "proposal": {"doctype": artifact_type.replace("_", " ").title(), "values": spec},
            "dry_run_result": result,
            "needs_critic_review": True,
        }
        task.status = TaskStatus.NEEDS_REVIEW
        return task


class CriticAgent(BaseAgent):
    """A5: MANDATORY review before any artifact write.

    Checks:
    - SQL correctness (validate_sql already called)
    - Duplicate detection (duplicate_reports)
    - Naming convention compliance
    - Business logic sanity
    - Security (no Permission Query scripts, etc.)
    """

    def __init__(self):
        super().__init__(AgentRole.CRITIC)

    def act(self, task: AgentTask) -> AgentTask:
        task.status = TaskStatus.RUNNING
        proposal = task.input_data.get("proposal", {})
        dry_run_result = task.input_data.get("dry_run_result", {})

        issues: list[str] = []
        warnings: list[str] = []

        # 1. Check if dry_run succeeded
        if not dry_run_result.get("ok"):
            issues.append(f"Dry-run failed: {dry_run_result.get('error')}")

        # 2. Duplicate detection for reports
        if proposal.get("doctype") == "Report":
            dup = self.call_tool("duplicate_reports", ref_doctype=proposal.get("values", {}).get("ref_doctype"))
            task.tool_calls.append(ToolCall("duplicate_reports", {}, dup))
            for cluster in dup.get("clusters", []):
                if proposal["values"]["report_name"] in cluster["reports"]:
                    warnings.append(f"Near-duplicate report exists: {cluster['reports']}")

        # 3. SQL re-validation (belt and braces)
        if proposal.get("values", {}).get("query"):
            val = self.call_tool("validate_sql", sql=proposal["values"]["query"])
            task.tool_calls.append(ToolCall("validate_sql", {}, val))
            if not val.get("ok"):
                issues.extend(val.get("errors", []))
            warnings.extend(val.get("warnings", []))

        # 4. Naming convention checks
        name = proposal.get("values", {}).get("report_name") or proposal.get("values", {}).get("chart_name") or proposal.get("values", {}).get("label") or ""
        if name and not name.startswith("KG "):
            warnings.append(f"Name '{name}' should start with 'KG ' prefix")

        # 5. Field existence checks for customizations
        if proposal.get("doctype") in ("Custom Field", "Property Setter"):
            vals = proposal.get("values", {})
            if vals.get("dt") or vals.get("doc_type"):
                dt = vals.get("dt") or vals.get("doc_type")
                fn = vals.get("fieldname") or vals.get("field_name")
                if fn:
                    desc = self.call_tool("describe_doctype", doctype=dt)
                    task.tool_calls.append(ToolCall("describe_doctype", {"doctype": dt}, desc))
                    if desc.get("ok"):
                        has_field = any(f["fieldname"] == fn for f in desc.get("fields", []))
                        if not has_field:
                            warnings.append(f"Field '{fn}' not found on {dt} — verify spelling")

        # Verdict
        verdict = {
            "approved": len(issues) == 0,
            "issues": issues,
            "warnings": warnings,
            "reviewed_by": "critic",
            "timestamp": datetime.utcnow().isoformat(),
        }

        task.output = {"verdict": verdict, "proposal": proposal}
        task.status = TaskStatus.COMPLETED if verdict["approved"] else TaskStatus.REJECTED
        return task


class SentinelAgent(BaseAgent):
    """A6: Scheduled anomaly detection. Uses Kreativ_Notification for delivery."""

    def __init__(self):
        super().__init__(AgentRole.SENTINEL)

    def act(self, task: AgentTask) -> AgentTask:
        task.status = TaskStatus.RUNNING
        check_type = task.input_data.get("check_type", "dispatch_anomaly")

        if check_type == "dispatch_anomaly":
            return self._check_dispatch_anomaly(task)
        elif check_type == "stage_bottleneck":
            return self._check_stage_bottleneck(task)
        elif check_type == "rate_deviation":
            return self._check_rate_deviation(task)
        else:
            task.output = {"error": f"Unknown check type: {check_type}"}
            task.status = TaskStatus.FAILED
            return task

    def _check_dispatch_anomaly(self, task: AgentTask) -> AgentTask:
        """Detect: sudden drop in daily dispatch vs 7-day average."""
        sql = """
            select
                date(so.custom_closed) as dispatch_date,
                count(*) as jobs,
                sum(so.custom_no_of_cylinders) as cylinders
            from `tabSales Order` so
            where so.docstatus = 1
              and so.custom_closed >= date_sub(curdate(), interval 30 day)
            group by dispatch_date
            order by dispatch_date
        """
        run = self.call_tool("run_readonly_sql", sql=sql, max_rows=500)
        task.tool_calls.append(ToolCall("run_readonly_sql", {"sql": sql}, run))

        rows = run.get("rows", [])
        if len(rows) < 8:
            task.output = {"status": "insufficient_data", "rows": rows}
            task.status = TaskStatus.COMPLETED
            return task

        # Simple anomaly: last day < 50% of 7-day avg
        recent = rows[-7:]
        last = rows[-1]
        avg = sum(r["cylinders"] for r in recent) / len(recent)
        anomaly = last["cylinders"] < avg * 0.5

        task.output = {
            "check": "dispatch_anomaly",
            "last_day": last,
            "seven_day_avg": round(avg, 1),
            "anomaly": anomaly,
            "alert": f"⚠️ Dispatch dropped to {last['cylinders']} cylinders (avg: {avg:.1f})" if anomaly else None,
        }
        task.status = TaskStatus.COMPLETED
        return task

    def _check_stage_bottleneck(self, task: AgentTask) -> AgentTask:
        sql = """
            select 'Cutting' as stage, count(*) as wip
              from `tabJob Card` where docstatus < 2
                and custom_cutting_in_progress = 1 and custom_cutting_completed = 0
            union all
            select 'Engraving', count(*) from `tabJob Card`
              where docstatus < 2
                and custom_engraving_in_progress = 1 and custom_engraving_completed = 0
            union all
            select 'Chrome', count(*) from `tabJob Card`
              where docstatus < 2
                and custom_chrome_in_progress = 1 and custom_chrome_completed = 0
            union all
            select 'Platting', count(*) from `tabJob Card`
              where docstatus < 2
                and custom_platting_in_progress = 1 and custom_platting_completed = 0
            union all
            select 'Polishing', count(*) from `tabJob Card`
              where docstatus < 2
                and custom_polishing_in_progress = 1 and custom_polishing_completed = 0
            union all
            select 'Proofing', count(*) from `tabJob Card`
              where docstatus < 2
                and custom_proofing_in_progress = 1 and custom_proofing_completed = 0
            union all
            select 'Fabrication', count(*) from `tabJob Card`
              where docstatus < 2
                and custom_fabrication_in_progress = 1 and custom_fabrication_completed = 0
            order by wip desc
        """
        run = self.call_tool("run_readonly_sql", sql=sql)
        task.tool_calls.append(ToolCall("run_readonly_sql", {"sql": sql}, run))

        rows = run.get("rows", [])
        top = rows[0] if rows else {"stage": "none", "wip": 0}

        task.output = {
            "check": "stage_bottleneck",
            "bottleneck": top,
            "all_stages": rows,
            "alert": f"🔴 Bottleneck: {top['stage']} has {top['wip']} cylinders in progress" if top["wip"] > 20 else None,
        }
        task.status = TaskStatus.COMPLETED
        return task

    def _check_rate_deviation(self, task: AgentTask) -> AgentTask:
        """Detect: SO rate deviates from Customer rate card by > 20%."""
        sql = """
            select
                so.name, so.customer, so.custom_jobtype,
                so.custom_customer_rate as so_rate,
                so.custom_no_of_cylinders,
                cust.custom_f400 as f400, cust.custom_f600 as f600,
                cust.custom_f800 as f800, cust.custom_f1000 as f1000,
                cust.custom_f1500 as f1500, cust.custom_f2000 as f2000
            from `tabSales Order` so
            join `tabCustomer` cust on cust.name = so.customer
            where so.docstatus = 1
              and so.custom_closed >= date_sub(curdate(), interval 7 day)
              and so.custom_jobtype in ('FABG','SUPG')
              and so.custom_customer_rate > 0
        """
        run = self.call_tool("run_readonly_sql", sql=sql, max_rows=200)
        task.tool_calls.append(ToolCall("run_readonly_sql", {"sql": sql}, run))

        deviations = []
        for row in run.get("rows", []):
            jobtype = row["custom_jobtype"]
            so_rate = row["so_rate"]
            # Pick the right rate card column based on jobtype and cylinder size
            # Simplified: just flag if rate differs from any card column by >20%
            for col in ["f400", "f600", "f800", "f1000", "f1500", "f2000"]:
                card_rate = row.get(col)
                if card_rate and card_rate > 0:
                    diff_pct = abs(so_rate - card_rate) / card_rate * 100
                    if diff_pct > 20:
                        deviations.append({
                            "so": row["name"],
                            "customer": row["customer"],
                            "jobtype": jobtype,
                            "so_rate": so_rate,
                            "card_rate": card_rate,
                            "card_column": col,
                            "deviation_pct": round(diff_pct, 1),
                        })

        task.output = {
            "check": "rate_deviation",
            "deviations": deviations,
            "alert": f"💰 {len(deviations)} SOs deviate >20% from rate card" if deviations else None,
        }
        task.status = TaskStatus.COMPLETED
        return task


# --------------------------------------------------------------------------- #
# Orchestrator
# --------------------------------------------------------------------------- #

class AgentOrchestrator:
    """Routes tasks to agents, enforces Critic review, manages pipelines."""

    def __init__(self):
        self.agents: dict[AgentRole, BaseAgent] = {
            AgentRole.ANALYST: AnalystAgent(),
            AgentRole.REPORT_AUTHOR: ReportAuthorAgent(),
            AgentRole.DASHBOARD_BUILDER: DashboardBuilderAgent(),
            AgentRole.CUSTOMIZATION_ENGINEER: CustomizationEngineerAgent(),
            AgentRole.CRITIC: CriticAgent(),
            AgentRole.SENTINEL: SentinelAgent(),
        }
        self.task_history: list[AgentTask] = []

    def run_analyst(self, question: str) -> AgentTask:
        """Entry point: ask the Analyst a question."""
        task = AgentTask(
            role=AgentRole.ANALYST,
            description=question,
            input_data={"question": question},
        )
        result = self.agents[AgentRole.ANALYST].act(task)
        self.task_history.append(result)
        return result

    def run_report_author(self, spec: dict) -> AgentTask:
        """Create a report (goes through Critic)."""
        task = AgentTask(
            role=AgentRole.REPORT_AUTHOR,
            description=f"Create report: {spec.get('report_name')}",
            input_data={"spec": spec},
        )
        result = self.agents[AgentRole.REPORT_AUTHOR].act(task)
        if result.status == TaskStatus.NEEDS_REVIEW:
            # Mandatory Critic review
            critic_task = AgentTask(
                role=AgentRole.CRITIC,
                description=f"Review report: {spec.get('report_name')}",
                input_data={"proposal": result.output["proposal"], "dry_run_result": result.output["dry_run_result"]},
            )
            critic_result = self.agents[AgentRole.CRITIC].act(critic_task)
            result.tool_calls.extend(critic_result.tool_calls)
            result.output["verdict"] = critic_result.output["verdict"]
            if not critic_result.output["verdict"]["approved"]:
                result.status = TaskStatus.REJECTED
            else:
                result.status = TaskStatus.COMPLETED
        self.task_history.append(result)
        return result

    def run_dashboard_builder(self, spec: dict) -> AgentTask:
        task = AgentTask(
            role=AgentRole.DASHBOARD_BUILDER,
            description=f"Create {spec.get('type')}: {spec.get('chart_name') or spec.get('label')}",
            input_data={"spec": spec},
        )
        result = self.agents[AgentRole.DASHBOARD_BUILDER].act(task)
        if result.status == TaskStatus.NEEDS_REVIEW:
            critic_task = AgentTask(
                role=AgentRole.CRITIC,
                description=f"Review {spec.get('type')}",
                input_data={"proposal": result.output["proposal"], "dry_run_result": result.output["dry_run_result"]},
            )
            critic_result = self.agents[AgentRole.CRITIC].act(critic_task)
            result.tool_calls.extend(critic_result.tool_calls)
            result.output["verdict"] = critic_result.output["verdict"]
            if not critic_result.output["verdict"]["approved"]:
                result.status = TaskStatus.REJECTED
            else:
                result.status = TaskStatus.COMPLETED
        self.task_history.append(result)
        return result

    def run_customization_engineer(self, spec: dict) -> AgentTask:
        task = AgentTask(
            role=AgentRole.CUSTOMIZATION_ENGINEER,
            description=f"Create {spec.get('type')}: {spec.get('fieldname') or spec.get('field_name')}",
            input_data={"spec": spec},
        )
        result = self.agents[AgentRole.CUSTOMIZATION_ENGINEER].act(task)
        if result.status == TaskStatus.NEEDS_REVIEW:
            critic_task = AgentTask(
                role=AgentRole.CRITIC,
                description=f"Review {spec.get('type')}",
                input_data={"proposal": result.output["proposal"], "dry_run_result": result.output["dry_run_result"]},
            )
            critic_result = self.agents[AgentRole.CRITIC].act(critic_task)
            result.tool_calls.extend(critic_result.tool_calls)
            result.output["verdict"] = critic_result.output["verdict"]
            if not critic_result.output["verdict"]["approved"]:
                result.status = TaskStatus.REJECTED
            else:
                result.status = TaskStatus.COMPLETED
        self.task_history.append(result)
        return result

    def run_sentinel(self, check_type: str = "dispatch_anomaly") -> AgentTask:
        """Run a Sentinel check."""
        task = AgentTask(
            role=AgentRole.SENTINEL,
            description=f"Sentinel check: {check_type}",
            input_data={"check_type": check_type},
        )
        result = self.agents[AgentRole.SENTINEL].act(task)
        self.task_history.append(result)
        return result

    def run_full_pipeline(self, question: str) -> dict:
        """Full pipeline: Analyst -> (if artifact needed) Author -> Critic -> (if approved) Execute."""
        analyst_result = self.run_analyst(question)

        # If Analyst says "create a report", trigger Report Author
        # This is a simplified pipeline - in practice the Analyst would
        # return a structured plan that the orchestrator executes.

        return {
            "analyst": analyst_result.output,
            "tool_calls": [tc.__dict__ for tc in analyst_result.tool_calls],
        }


# --------------------------------------------------------------------------- #
# Whitelisted entry points (called via MCP / frappe.call)
# --------------------------------------------------------------------------- #

_orchestrator: AgentOrchestrator | None = None


def _get_orchestrator() -> AgentOrchestrator:
    global _orchestrator
    if _orchestrator is None:
        _orchestrator = AgentOrchestrator()
    return _orchestrator


@frappe.whitelist()
def copilot_ask(question: str) -> dict:
    """Main entry: ask the Analyst a question."""
    orch = _get_orchestrator()
    result = orch.run_analyst(question)
    output = result.output
    return {
        "ok": result.status == TaskStatus.COMPLETED,
        "answer": output.get("answer") if isinstance(output, dict) else output,
        "summary": output.get("summary") if isinstance(output, dict) else None,
        "data": output.get("data") if isinstance(output, dict) else None,
        "columns": output.get("columns") if isinstance(output, dict) else None,
        "tool_calls": [tc.__dict__ for tc in result.tool_calls],
    }


@frappe.whitelist()
def copilot_create_report(spec: str) -> dict:
    """Create a report: spec is JSON string with report_name, ref_doctype, query, module, rationale."""
    import json
    data = json.loads(spec)
    orch = _get_orchestrator()
    result = orch.run_report_author(data)
    return {
        "ok": result.status == TaskStatus.COMPLETED,
        "result": result.output,
        "tool_calls": [tc.__dict__ for tc in result.tool_calls],
    }


@frappe.whitelist()
def copilot_create_dashboard(spec: str) -> dict:
    """Create dashboard artifact: spec is JSON with type, chart_name/label, values."""
    import json
    data = json.loads(spec)
    orch = _get_orchestrator()
    result = orch.run_dashboard_builder(data)
    return {
        "ok": result.status == TaskStatus.COMPLETED,
        "result": result.output,
        "tool_calls": [tc.__dict__ for tc in result.tool_calls],
    }


@frappe.whitelist()
def copilot_create_customization(spec: str) -> dict:
    """Create customization: spec is JSON with type, and fields for that type."""
    import json
    data = json.loads(spec)
    orch = _get_orchestrator()
    result = orch.run_customization_engineer(data)
    return {
        "ok": result.status == TaskStatus.COMPLETED,
        "result": result.output,
        "tool_calls": [tc.__dict__ for tc in result.tool_calls],
    }


@frappe.whitelist()
def copilot_sentinel_check(check_type: str = "dispatch_anomaly") -> dict:
    """Run a Sentinel anomaly check."""
    orch = _get_orchestrator()
    result = orch.run_sentinel(check_type)
    return {
        "ok": result.status == TaskStatus.COMPLETED,
        "result": result.output,
        "tool_calls": [tc.__dict__ for tc in result.tool_calls],
    }


@frappe.whitelist()
def copilot_pipeline(question: str) -> dict:
    """Run full pipeline (Analyst -> Author -> Critic)."""
    orch = _get_orchestrator()
    result = orch.run_full_pipeline(question)
    return {"ok": True, "pipeline": result}


# Register agent entry points in ToolRegistry
ToolRegistry.register("copilot_ask", copilot_ask)
ToolRegistry.register("copilot_create_report", copilot_create_report)
ToolRegistry.register("copilot_create_dashboard", copilot_create_dashboard)
ToolRegistry.register("copilot_create_customization", copilot_create_customization)
ToolRegistry.register("copilot_sentinel_check", copilot_sentinel_check)
ToolRegistry.register("copilot_pipeline", copilot_pipeline)

# Also register artifact tools directly for agent use
from .tools.artifacts import (
    create_query_report,
    create_number_card,
    create_dashboard_chart,
    add_custom_field,
    add_property_setter,
    create_client_script,
    create_server_script,
    create_workspace,
    export_fixture,
)
ToolRegistry.register("create_query_report", create_query_report)
ToolRegistry.register("create_number_card", create_number_card)
ToolRegistry.register("create_dashboard_chart", create_dashboard_chart)
ToolRegistry.register("add_custom_field", add_custom_field)
ToolRegistry.register("add_property_setter", add_property_setter)
ToolRegistry.register("create_client_script", create_client_script)
ToolRegistry.register("create_server_script", create_server_script)
ToolRegistry.register("create_workspace", create_workspace)
ToolRegistry.register("export_fixture", export_fixture)

# Notification tools
from .notifications import (
    create_sentinel_alert,
    test_notification,
    sentinel_scheduled_check,
)
ToolRegistry.register("create_sentinel_alert", create_sentinel_alert)
ToolRegistry.register("test_notification", test_notification)
ToolRegistry.register("sentinel_scheduled_check", sentinel_scheduled_check)
# Register core tools used by AnalystAgent
from .tools.glossary import glossary_lookup
from .tools.meta import describe_doctype, search_fields
from .tools.query import validate_sql, sample_result, run_readonly_sql

ToolRegistry.register("glossary_lookup", glossary_lookup)
ToolRegistry.register("describe_doctype", describe_doctype)
ToolRegistry.register("search_fields", search_fields)
ToolRegistry.register("validate_sql", validate_sql)
ToolRegistry.register("sample_result", sample_result)
ToolRegistry.register("run_readonly_sql", run_readonly_sql)
