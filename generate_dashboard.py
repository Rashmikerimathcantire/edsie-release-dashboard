#!/usr/bin/env python3
"""
EDSIE Release Dashboard Generator - DNA Prioritization Board (Board 2734)
Queries Jira Cloud via /rest/api/3/search/jql, reconciles parent tickets
and subtasks, and outputs an executive-grade standalone index.html for GitHub Pages.
"""

import os
import json
import base64
import datetime
import urllib.request
import urllib.parse
from typing import List, Dict, Any

# ---------------------------------------------------------
# Configuration & Credentials (Read from GitHub Secrets)
# ---------------------------------------------------------
JIRA_BASE_URL = os.getenv("JIRA_BASE_URL", "https://canadian-tire.atlassian.net").rstrip("/")
JIRA_USER_EMAIL = os.getenv("JIRA_USER_EMAIL")
JIRA_API_TOKEN = os.getenv("JIRA_API_TOKEN")

OUTPUT_FILE = os.getenv("OUTPUT_FILE", "index.html")
DASHBOARD_OWNER = os.getenv("DASHBOARD_OWNER", "Rashmi Kerimath")

# JQL strictly scoped to DNA Prioritization Board (Board 2734)
# Status 10700: Prioritized (Ready for QA)
# Status 10800: Work In Progress (In QA)
JQL_PARENTS = (
    'project = EDSIE AND component in ("DPM Intake", "DPM Intake\ufeff") '
    'AND issuetype not in (10000) AND status in (10700, 10800) '
    'ORDER BY updated DESC'
)

def get_auth_headers() -> Dict[str, str]:
    if not JIRA_USER_EMAIL or not JIRA_API_TOKEN:
        raise ValueError("Missing JIRA_USER_EMAIL or JIRA_API_TOKEN environment variables.")
    raw_creds = f"{JIRA_USER_EMAIL}:{JIRA_API_TOKEN}"
    encoded_creds = base64.b64encode(raw_creds.encode("utf-8")).decode("utf-8")
    return {
        "Authorization": f"Basic {encoded_creds}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "ReleaseDashboardGenerator/2.0"
    }

def jira_search(jql: str, fields: List[str]) -> List[Dict[str, Any]]:
    """Executes a JQL search using the Jira Cloud /rest/api/3/search/jql endpoint with token pagination."""
    headers = get_auth_headers()
    all_issues = []
    next_page_token = None
    max_results = 100

    print(f"Executing JQL: {jql}")
    while True:
        payload = {
            "jql": jql,
            "maxResults": max_results,
            "fields": fields
        }
        if next_page_token:
            payload["nextPageToken"] = next_page_token

        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{JIRA_BASE_URL}/rest/api/3/search/jql",
            data=data,
            headers=headers,
            method="POST"
        )

        try:
            with urllib.request.urlopen(req) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"Jira API error: HTTP {resp.status}")
                result = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            error_body = e.read().decode("utf-8")
            raise RuntimeError(f"Jira API call failed with HTTP {e.code}: {error_body}")

        issues = result.get("issues", [])
        all_issues.extend(issues)
        print(f"  Retrieved {len(all_issues)} records so far...")

        is_last = result.get("isLast", False)
        next_page_token = result.get("nextPageToken")

        if is_last or not next_page_token or not issues:
            break

    return all_issues

def process_data():
    """Queries Jira and structures parents, subtasks, and zero-subtask tickets."""
    parent_issues = jira_search(
        JQL_PARENTS,
        ["key", "summary", "status", "subtasks", "updated"]
    )

    active_items = []
    zero_subtask_items = []
    parent_keys = [p["key"] for p in parent_issues]

    if not parent_keys:
        print("No active parent tickets found.")
        return [], []

    all_subtasks_raw = []
    chunk_size = 50
    for i in range(0, len(parent_keys), chunk_size):
        chunk = parent_keys[i:i + chunk_size]
        parents_clause = ", ".join(chunk)
        jql_subtasks = (
            f"project = EDSIE AND parent in ({parents_clause}) "
            f"AND issuetype in subTaskIssueTypes()"
        )
        all_subtasks_raw.extend(
            jira_search(jql_subtasks, ["key", "summary", "status", "parent"])
        )

    subtasks_by_parent: Dict[str, List[Dict[str, Any]]] = {k: [] for k in parent_keys}
    for st in all_subtasks_raw:
        parent_info = st.get("fields", {}).get("parent", {})
        pkey = parent_info.get("key")
        if pkey in subtasks_by_parent:
            status_obj = st.get("fields", {}).get("status", {})
            status_name = status_obj.get("name", "").upper()
            status_cat = status_obj.get("statusCategory", {}).get("key", "").lower()
            is_done = (status_cat == "done" or status_name in ["DONE", "CLOSED", "RESOLVED"])

            subtasks_by_parent[pkey].append({
                "key": st["key"],
                "summary": st.get("fields", {}).get("summary", ""),
                "status": status_name,
                "is_done": is_done
            })

    for p in parent_issues:
        pkey = p["key"]
        summary = p.get("fields", {}).get("summary", "")
        status_obj = p.get("fields", {}).get("status", {})
        status_id = str(status_obj.get("id", ""))
        col_name = "Prioritized" if status_id == "10700" else "Work In Progress"

        children = subtasks_by_parent.get(pkey, [])
        total_st = len(children)

        if total_st == 0:
            zero_subtask_items.append({
                "key": pkey,
                "title": summary,
                "column": col_name
            })
        else:
            pending_st = [st for st in children if not st["is_done"]]
            done_count = total_st - len(pending_st)

            has_signoff = any("signoff" in s["summary"].lower() for s in pending_st)

            pending_st_sorted = sorted(
                pending_st,
                key=lambda x: (1 if "signoff" in x["summary"].lower() else 0, x["key"])
            )

            active_items.append({
                "key": pkey,
                "title": summary,
                "column": col_name,
                "total": total_st,
                "pending": len(pending_st),
                "done": done_count,
                "has_signoff": has_signoff,
                "is_all_done": (len(pending_st) == 0 and total_st > 0),
                "subtasks": [
                    {"key": s["key"], "summary": s["summary"], "status": s["status"]}
                    for s in pending_st_sorted
                ]
            })

    active_items.sort(key=lambda x: (0 if x["pending"] > 0 else 1, -x["pending"]))
    return active_items, zero_subtask_items

def generate_html(active_items: List[Dict], zero_items: List[Dict]):
    """Generates the modern executive standalone HTML Release Dashboard."""
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_tz = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    now_ist = now_utc.astimezone(ist_tz)
    timestamp_str = now_ist.strftime("%Y-%m-%d %H:%M IST (%A)")

    active_json = json.dumps(active_items, indent=2)
    zero_json = json.dumps(zero_items, indent=2)

    total_prioritized = len([p for p in active_items + zero_items if p["column"] == "Prioritized"])
    total_wip = len([p for p in active_items + zero_items if p["column"] == "Work In Progress"])
    total_scope = total_prioritized + total_wip

    active_prioritized = len([p for p in active_items if p["column"] == "Prioritized"])
    active_wip = len([p for p in active_items if p["column"] == "Work In Progress"])
    active_count = len(active_items)

    zero_prioritized = len([p for p in zero_items if p["column"] == "Prioritized"])
    zero_wip = len([p for p in zero_items if p["column"] == "Work In Progress"])
    zero_count = len(zero_items)

    total_pending_st = sum(i["pending"] for i in active_items)
    total_signoffs = sum(1 for i in active_items if i.get("has_signoff", False))
    total_completed_initiatives = sum(1 for i in active_items if i.get("is_all_done", False))

    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta http-equiv="refresh" content="1800">
  <title>EDSIE Release Dashboard - DNA Prioritization Board (2734)</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@500;600&display=swap" rel="stylesheet">
  <style>
    :root {{
      --font-main: 'Inter', -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      --font-mono: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      
      --bg: #090d16;
      --surface: #111827;
      --surface-elevated: #1f2937;
      --border: #374151;
      --border-subtle: #1f2937;
      --text: #f9fafb;
      --text-muted: #9ca3af;
      --text-faint: #6b7280;

      --accent: #38bdf8;
      --accent-hover: #0284c7;
      --accent-glow: rgba(56, 189, 248, 0.15);

      --col-wip: #3b82f6;
      --col-prioritized: #f59e0b;
      --col-done: #10b981;
      --col-signoff: #ec4899;
      --col-zero: #ef4444;

      --btn-bg: #1f2937;
      --btn-hover: #374151;
      --shadow-card: 0 4px 12px rgba(0, 0, 0, 0.25);
      --shadow-card-hover: 0 8px 24px rgba(0, 0, 0, 0.4);
    }}

    body.light-theme {{
      --bg: #f8fafc;
      --surface: #ffffff;
      --surface-elevated: #f1f5f9;
      --border: #e2e8f0;
      --border-subtle: #f1f5f9;
      --text: #0f172a;
      --text-muted: #64748b;
      --text-faint: #94a3b8;

      --accent: #0284c7;
      --accent-hover: #0369a1;
      --accent-glow: rgba(2, 132, 199, 0.1);

      --btn-bg: #f1f5f9;
      --btn-hover: #e2e8f0;
      --shadow-card: 0 4px 12px rgba(15, 23, 42, 0.06);
      --shadow-card-hover: 0 8px 24px rgba(15, 23, 42, 0.12);
    }}

    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: var(--font-main);
      background: var(--bg);
      color: var(--text);
      padding: 24px 32px;
      line-height: 1.5;
      transition: background 0.2s ease, color 0.2s ease;
      min-height: 100vh;
      display: flex;
      flex-direction: column;
    }}

    header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 24px;
      padding-bottom: 20px;
      border-bottom: 1px solid var(--border);
      flex-wrap: wrap;
      gap: 16px;
    }}
    .brand-group {{ display: flex; align-items: center; gap: 12px; }}
    .brand-logo {{
      width: 40px;
      height: 40px;
      border-radius: 10px;
      background: linear-gradient(135deg, #0284c7, #38bdf8);
      display: flex;
      align-items: center;
      justify-content: center;
      font-weight: 800;
      font-size: 1.2rem;
      color: #fff;
      box-shadow: 0 2px 10px rgba(56, 189, 248, 0.3);
    }}
    .brand-text h1 {{
      font-size: 1.5rem;
      font-weight: 800;
      letter-spacing: -0.02em;
      display: flex;
      align-items: center;
      gap: 10px;
    }}
    .live-pulse {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      font-size: 0.72rem;
      font-weight: 600;
      color: #10b981;
      background: rgba(16, 185, 129, 0.12);
      padding: 3px 8px;
      border-radius: 999px;
      border: 1px solid rgba(16, 185, 129, 0.25);
      text-transform: uppercase;
      letter-spacing: 0.05em;
    }}
    .pulse-dot {{
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: #10b981;
      box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.7);
      animation: pulse 2s infinite;
    }}
    @keyframes pulse {{
      0% {{ transform: scale(0.95); box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.7); }}
      70% {{ transform: scale(1); box-shadow: 0 0 0 6px rgba(16, 185, 129, 0); }}
      100% {{ transform: scale(0.95); box-shadow: 0 0 0 0 rgba(16, 185, 129, 0); }}
    }}
    .brand-sub {{ color: var(--text-muted); font-size: 0.88rem; margin-top: 2px; }}

    .header-actions {{ display: flex; align-items: center; gap: 8px; }}
    .icon-btn {{
      background: var(--btn-bg);
      border: 1px solid var(--border);
      color: var(--text);
      padding: 8px 14px;
      border-radius: 8px;
      cursor: pointer;
      font-weight: 600;
      font-size: 0.85rem;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      transition: all 0.15s ease;
    }}
    .icon-btn:hover {{ background: var(--btn-hover); border-color: var(--text-muted); }}

    .kpi-row {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
      gap: 16px;
      margin-bottom: 24px;
    }}
    .kpi-card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 18px 22px;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      box-shadow: var(--shadow-card);
      transition: transform 0.15s ease, box-shadow 0.15s ease;
    }}
    .kpi-card:hover {{
      transform: translateY(-2px);
      box-shadow: var(--shadow-card-hover);
    }}
    .kpi-header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 10px;
    }}
    .kpi-title {{
      font-size: 0.72rem;
      font-weight: 700;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: var(--text-muted);
    }}
    .kpi-icon {{ font-size: 1.1rem; opacity: 0.85; }}
    .kpi-val {{
      font-size: 2.25rem;
      font-weight: 800;
      line-height: 1.1;
      margin-bottom: 8px;
      letter-spacing: -0.02em;
    }}
    .kpi-val.total {{ color: var(--text); }}
    .kpi-val.pending {{ color: #38bdf8; }}
    .kpi-val.subtasks {{ color: #f59e0b; }}
    .kpi-val.triage {{ color: #ef4444; }}
    .kpi-subtext {{
      font-size: 0.82rem;
      color: var(--text-muted);
      font-weight: 500;
      display: flex;
      align-items: center;
      gap: 6px;
    }}

    .nav-tabs {{
      display: flex;
      gap: 10px;
      margin-bottom: 20px;
      border-bottom: 1px solid var(--border);
      padding-bottom: 14px;
      flex-wrap: wrap;
    }}
    .tab-btn {{
      background: var(--btn-bg);
      border: 1px solid var(--border);
      color: var(--text-muted);
      padding: 8px 18px;
      border-radius: 8px;
      cursor: pointer;
      font-weight: 600;
      font-size: 0.88rem;
      display: inline-flex;
      align-items: center;
      gap: 8px;
      transition: all 0.15s ease;
    }}
    .tab-btn:hover {{ color: var(--text); background: var(--btn-hover); }}
    .tab-btn.active {{
      background: var(--accent);
      color: #0b1120;
      border-color: var(--accent);
      font-weight: 700;
    }}
    .tab-badge {{
      background: rgba(0, 0, 0, 0.15);
      padding: 2px 7px;
      border-radius: 999px;
      font-size: 0.75rem;
      font-weight: 700;
    }}
    .tab-btn.active .tab-badge {{
      background: #0b1120;
      color: var(--accent);
    }}

    .controls {{
      display: flex;
      gap: 14px;
      margin-bottom: 20px;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
    }}
    .search-box {{
      position: relative;
      flex: 1;
      min-width: 280px;
      max-width: 480px;
    }}
    .search-icon {{
      position: absolute;
      left: 14px;
      top: 50%;
      transform: translateY(-50%);
      color: var(--text-muted);
      font-size: 0.95rem;
      pointer-events: none;
    }}
    .search-input {{
      width: 100%;
      padding: 10px 14px 10px 38px;
      background: var(--surface);
      border: 1px solid var(--border);
      color: var(--text);
      border-radius: 8px;
      font-size: 0.9rem;
      font-family: inherit;
      outline: none;
      transition: border-color 0.15s ease, box-shadow 0.15s ease;
    }}
    .search-input:focus {{
      border-color: var(--accent);
      box-shadow: 0 0 0 3px var(--accent-glow);
    }}
    .filter-chips {{
      display: flex;
      gap: 8px;
      align-items: center;
      flex-wrap: wrap;
    }}
    .chip {{
      background: var(--surface);
      border: 1px solid var(--border);
      color: var(--text-muted);
      padding: 6px 14px;
      border-radius: 999px;
      cursor: pointer;
      font-size: 0.82rem;
      font-weight: 600;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      transition: all 0.15s ease;
    }}
    .chip:hover {{ color: var(--text); border-color: var(--text-muted); }}
    .chip.active {{
      background: var(--surface-elevated);
      color: var(--text);
      border-color: var(--accent);
      box-shadow: 0 0 0 2px var(--accent-glow);
    }}
    .action-group {{ display: flex; gap: 8px; }}

    .grid-view {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(420px, 1fr));
      gap: 18px;
    }}
    .row-view {{
      display: flex;
      flex-direction: column;
      gap: 12px;
    }}

    .ticket-card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-left: 4px solid var(--border);
      border-radius: 10px;
      padding: 16px 20px;
      display: flex;
      flex-direction: column;
      box-shadow: var(--shadow-card);
      transition: transform 0.15s ease, box-shadow 0.15s ease, border-color 0.15s ease;
    }}
    .ticket-card:hover {{
      transform: translateY(-2px);
      box-shadow: var(--shadow-card-hover);
    }}
    .ticket-card.col-wip {{ border-left-color: var(--col-wip); }}
    .ticket-card.col-prioritized {{ border-left-color: var(--col-prioritized); }}
    .ticket-card.status-completed {{ border-left-color: var(--col-done); }}

    .ticket-header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 8px;
      gap: 8px;
    }}
    .key-group {{ display: flex; align-items: center; gap: 8px; }}
    .ticket-key {{
      color: var(--accent);
      text-decoration: none;
      font-weight: 700;
      font-size: 1rem;
      font-family: var(--font-mono);
      letter-spacing: -0.01em;
    }}
    .ticket-key:hover {{ text-decoration: underline; }}
    .copy-btn {{
      background: none;
      border: none;
      color: var(--text-faint);
      cursor: pointer;
      font-size: 0.85rem;
      padding: 2px 4px;
      border-radius: 4px;
      display: inline-flex;
      align-items: center;
      transition: color 0.15s ease;
    }}
    .copy-btn:hover {{ color: var(--accent); }}

    .badge-group {{ display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }}
    .col-pill {{
      font-size: 0.72rem;
      font-weight: 600;
      padding: 3px 8px;
      border-radius: 999px;
      background: var(--surface-elevated);
      color: var(--text-muted);
      border: 1px solid var(--border);
    }}
    .signoff-pill {{
      font-size: 0.72rem;
      font-weight: 700;
      padding: 3px 8px;
      border-radius: 999px;
      background: rgba(236, 72, 153, 0.15);
      color: #f472b6;
      border: 1px solid rgba(236, 72, 153, 0.3);
      display: inline-flex;
      align-items: center;
      gap: 4px;
    }}
    .completed-pill {{
      font-size: 0.72rem;
      font-weight: 700;
      padding: 3px 8px;
      border-radius: 999px;
      background: rgba(16, 185, 129, 0.15);
      color: #34d399;
      border: 1px solid rgba(16, 185, 129, 0.3);
      display: inline-flex;
      align-items: center;
      gap: 4px;
    }}

    .ticket-title {{
      font-weight: 600;
      margin-bottom: 14px;
      font-size: 0.95rem;
      color: var(--text);
      line-height: 1.4;
    }}

    .progress-wrap {{ margin-bottom: 12px; }}
    .progress-text {{
      display: flex;
      justify-content: space-between;
      font-size: 0.8rem;
      color: var(--text-muted);
      margin-bottom: 6px;
    }}
    .progress-text strong {{ color: var(--text); }}
    .progress-bar {{
      height: 8px;
      background: var(--surface-elevated);
      border-radius: 999px;
      overflow: hidden;
      border: 1px solid var(--border-subtle);
    }}
    .progress-fill {{
      height: 100%;
      background: linear-gradient(90deg, #10b981, #059669);
      border-radius: 999px;
      transition: width 0.3s ease;
    }}

    .subtasks-toggle {{
      background: var(--surface-elevated);
      border: 1px solid var(--border);
      color: var(--accent);
      padding: 8px 12px;
      border-radius: 6px;
      cursor: pointer;
      font-size: 0.82rem;
      font-weight: 600;
      display: flex;
      justify-content: space-between;
      align-items: center;
      user-select: none;
      transition: background 0.15s ease;
    }}
    .subtasks-toggle:hover {{ background: var(--btn-hover); }}
    .toggle-arrow {{ transition: transform 0.2s ease; font-size: 0.75rem; }}
    .toggle-arrow.open {{ transform: rotate(180deg); }}

    .subtask-list {{
      list-style: none;
      margin-top: 10px;
      max-height: 280px;
      overflow-y: auto;
      display: none;
      flex-direction: column;
      gap: 6px;
      padding-right: 4px;
    }}
    .subtask-list::-webkit-scrollbar {{ width: 6px; }}
    .subtask-list::-webkit-scrollbar-track {{ background: transparent; }}
    .subtask-list::-webkit-scrollbar-thumb {{ background: var(--border); border-radius: 4px; }}

    .subtask-item {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      background: rgba(0, 0, 0, 0.15);
      padding: 7px 10px;
      border-radius: 6px;
      font-size: 0.82rem;
      border: 1px solid var(--border);
      gap: 10px;
    }}
    body.light-theme .subtask-item {{ background: #f8fafc; }}
    .subtask-link {{
      color: var(--text);
      text-decoration: none;
      display: inline-flex;
      align-items: baseline;
      gap: 6px;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }}
    .subtask-link:hover {{ color: var(--accent); }}
    .st-key {{ font-family: var(--font-mono); font-weight: 600; color: var(--accent); font-size: 0.8rem; }}
    .st-summary {{ overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}

    .status-badge {{
      font-size: 0.68rem;
      padding: 2px 7px;
      border-radius: 4px;
      font-weight: 700;
      white-space: nowrap;
      letter-spacing: 0.04em;
      text-transform: uppercase;
    }}
    .status-todo {{ background: rgba(245, 158, 11, 0.15); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.25); }}
    .status-inprogress {{ background: rgba(59, 130, 246, 0.15); color: #60a5fa; border: 1px solid rgba(59, 130, 246, 0.25); }}
    .status-signoff {{ background: rgba(236, 72, 153, 0.15); color: #f472b6; border: 1px solid rgba(236, 72, 153, 0.25); }}
    .badge-zero {{ background: rgba(239, 68, 68, 0.15); color: #f87171; border: 1px solid rgba(239, 68, 68, 0.25); font-weight: 600; font-size: 0.75rem; padding: 4px 8px; border-radius: 6px; display: inline-flex; align-items: center; gap: 6px; }}

    footer {{
      margin-top: auto;
      padding-top: 32px;
      border-top: 1px solid var(--border);
      text-align: center;
      color: var(--text-muted);
      font-size: 0.82rem;
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 12px;
    }}
    .footer-left {{ display: flex; align-items: center; gap: 8px; }}
    .footer-right {{ color: var(--text-faint); font-family: var(--font-mono); font-size: 0.78rem; }}

    .toast {{
      position: fixed;
      bottom: 24px;
      right: 24px;
      background: #10b981;
      color: #ffffff;
      padding: 10px 18px;
      border-radius: 8px;
      font-size: 0.85rem;
      font-weight: 600;
      box-shadow: 0 4px 16px rgba(0, 0, 0, 0.3);
      opacity: 0;
      transform: translateY(10px);
      transition: all 0.2s ease;
      pointer-events: none;
      z-index: 1000;
    }}
    .toast.show {{ opacity: 1; transform: translateY(0); }}
  </style>
</head>
<body>

  <header>
    <div class="brand-group">
      <div class="brand-logo">E</div>
      <div class="brand-text">
        <h1>
          Release Dashboard
          <span class="live-pulse"><span class="pulse-dot"></span> Live Jira Sync</span>
        </h1>
        <div class="brand-sub">DNA Prioritization Board (Board 2734) • Space EDSIE</div>
      </div>
    </div>
    <div class="header-actions">
      <button class="icon-btn" id="viewToggle" onclick="toggleView()">☰ Row View</button>
      <button class="icon-btn" onclick="toggleTheme()">☀️ / 🌙 Theme</button>
    </div>
  </header>

  <div class="kpi-row">
    <div class="kpi-card">
      <div class="kpi-header">
        <div class="kpi-title">Total Board Scope</div>
        <div class="kpi-icon">🎯</div>
      </div>
      <div class="kpi-val total">{total_scope}</div>
      <div class="kpi-subtext">{total_prioritized} Prioritized • {total_wip} Work In Progress</div>
    </div>

    <div class="kpi-card">
      <div class="kpi-header">
        <div class="kpi-title">Tickets With Work</div>
        <div class="kpi-icon">📋</div>
      </div>
      <div class="kpi-val pending">{active_count}</div>
      <div class="kpi-subtext">{active_prioritized} Prioritized • {active_wip} Work In Progress</div>
    </div>

    <div class="kpi-card">
      <div class="kpi-header">
        <div class="kpi-title">Total Pending Subtasks</div>
        <div class="kpi-icon">⏳</div>
      </div>
      <div class="kpi-val subtasks">{total_pending_st}</div>
      <div class="kpi-subtext">Open tasks requiring action across active initiatives</div>
    </div>

    <div class="kpi-card">
      <div class="kpi-header">
        <div class="kpi-title">Zero Subtask Triage</div>
        <div class="kpi-icon">🚨</div>
      </div>
      <div class="kpi-val triage">{zero_count}</div>
      <div class="kpi-subtext">{zero_prioritized} Prioritized • {zero_wip} WIP (Needs Breakdown)</div>
    </div>
  </div>

  <div class="nav-tabs">
    <button class="tab-btn active" onclick="setTab('active', event)">
      📋 Active Execution <span class="tab-badge">{len(active_items)}</span>
    </button>
    <button class="tab-btn" onclick="setTab('zero', event)">
      🚨 Zero-Subtask Triage <span class="tab-badge">{len(zero_items)}</span>
    </button>
    <button class="tab-btn" onclick="setTab('signoff', event)">
      🏁 Signoff Watchlist <span class="tab-badge">{total_signoffs}</span>
    </button>
    <button class="tab-btn" onclick="setTab('completed', event)">
      ✅ Ready for Closure <span class="tab-badge">{total_completed_initiatives}</span>
    </button>
  </div>

  <div class="controls">
    <div class="search-box">
      <span class="search-icon">🔍</span>
      <input type="text" class="search-input" id="searchInput" placeholder="Filter by ticket key, title, or subtask table...">
    </div>

    <div class="filter-chips">
      <div class="chip active" onclick="setFilter('ALL', this)">All Columns</div>
      <div class="chip" onclick="setFilter('Work In Progress', this)">Work In Progress</div>
      <div class="chip" onclick="setFilter('Prioritized', this)">Prioritized</div>
    </div>

    <div class="action-group">
      <button class="icon-btn" onclick="toggleAllSubtasks(true)">⏬ Expand All</button>
      <button class="icon-btn" onclick="toggleAllSubtasks(false)">⏫ Collapse All</button>
    </div>
  </div>

  <div class="grid-view" id="container"></div>

  <footer>
    <div class="footer-left">
      <span>Owner: <strong>{DASHBOARD_OWNER}</strong></span>
      <span>•</span>
      <span>DNA Analytics & Engineering</span>
    </div>
    <div class="footer-right">
      Last synced: {timestamp_str}
    </div>
  </footer>

  <div id="toast" class="toast">Copied to clipboard!</div>

  <script>
    const activeData = {active_json};
    const zeroData = {zero_json};

    let currentTab = 'active';
    let currentFilter = 'ALL';
    let isGridView = true;

    const container = document.getElementById('container');
    const searchInput = document.getElementById('searchInput');

    function setTab(tab, e) {{
      currentTab = tab;
      document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
      e.currentTarget.classList.add('active');
      render();
    }}

    function setFilter(filter, el) {{
      currentFilter = filter;
      document.querySelectorAll('.filter-chips .chip').forEach(c => c.classList.remove('active'));
      el.classList.add('active');
      render();
    }}

    function toggleTheme() {{
      document.body.classList.toggle('light-theme');
    }}

    function toggleView() {{
      isGridView = !isGridView;
      container.className = isGridView ? 'grid-view' : 'row-view';
      document.getElementById('viewToggle').innerText = isGridView ? '☰ Row View' : '⊞ Grid View';
    }}

    function toggleAllSubtasks(expand) {{
      document.querySelectorAll('.subtask-list').forEach(el => {{
        el.style.display = expand ? 'flex' : 'none';
      }});
      document.querySelectorAll('.toggle-arrow').forEach(arr => {{
        if (expand) arr.classList.add('open');
        else arr.classList.remove('open');
      }});
    }}

    function toggleDropdown(key) {{
      const el = document.getElementById(`list-${{key}}`);
      const arrow = document.getElementById(`arrow-${{key}}`);
      if (!el) return;
      const isHidden = (el.style.display === 'none' || el.style.display === '');
      el.style.display = isHidden ? 'flex' : 'none';
      if (arrow) {{
        if (isHidden) arrow.classList.add('open');
        else arrow.classList.remove('open');
      }}
    }}

    function copyKey(key, e) {{
      e.stopPropagation();
      navigator.clipboard.writeText(key).then(() => {{
        const toast = document.getElementById('toast');
        toast.innerText = `Copied ${{key}} to clipboard!`;
        toast.classList.add('show');
        setTimeout(() => toast.classList.remove('show'), 2000);
      }});
    }}

    function render() {{
      const q = searchInput.value.toLowerCase().trim();
      container.innerHTML = '';

      if (currentTab === 'active' || currentTab === 'completed') {{
        const targetList = activeData.filter(item => {{
          if (currentTab === 'completed') return item.is_all_done;
          return !item.is_all_done;
        }});

        targetList.filter(item => {{
          const colMatch = currentFilter === 'ALL' || item.column === currentFilter;
          const qMatch = item.key.toLowerCase().includes(q) ||
                         item.title.toLowerCase().includes(q) ||
                         item.subtasks.some(st => st.summary.toLowerCase().includes(q) || st.key.toLowerCase().includes(q));
          return colMatch && qMatch;
        }}).forEach(item => {{
          const pct = Math.round((item.done / item.total) * 100);
          const colClass = item.is_all_done ? 'status-completed' : (item.column === 'Prioritized' ? 'col-prioritized' : 'col-wip');

          const card = document.createElement('div');
          card.className = `ticket-card ${{colClass}}`;
          card.innerHTML = `
            <div class="ticket-header">
              <div class="key-group">
                <a href="{JIRA_BASE_URL}/browse/${{item.key}}" target="_blank" class="ticket-key">${{item.key}}</a>
                <button class="copy-btn" onclick="copyKey('${{item.key}}', event)" title="Copy Key">📋</button>
              </div>
              <div class="badge-group">
                <span class="col-pill">${{item.column}}</span>
                ${{item.has_signoff ? '<span class="signoff-pill">🏁 Signoff Pending</span>' : ''}}
                ${{item.is_all_done ? '<span class="completed-pill">✅ 100% Done</span>' : ''}}
              </div>
            </div>

            <div class="ticket-title">${{item.title}}</div>

            <div class="progress-wrap">
              <div class="progress-text">
                <span><strong>${{item.pending}} of ${{item.total}} pending</strong></span>
                <span>${{item.done}} Done (${{pct}}%)</span>
              </div>
              <div class="progress-bar">
                <div class="progress-fill" style="width: ${{pct}}%"></div>
              </div>
            </div>

            <div class="subtasks-toggle" onclick="toggleDropdown('${{item.key}}')">
              <span>View Subtasks (${{item.subtasks.length}})</span>
              <span class="toggle-arrow" id="arrow-${{item.key}}">▼</span>
            </div>

            <ul class="subtask-list" id="list-${{item.key}}">
              ${{item.subtasks.map(st => {{
                let badgeClass = 'status-todo';
                if (st.status === 'IN PROGRESS') badgeClass = 'status-inprogress';
                if (st.summary.toLowerCase().includes('signoff')) badgeClass = 'status-signoff';
                return `
                  <li class="subtask-item">
                    <a href="{JIRA_BASE_URL}/browse/${{st.key}}" target="_blank" class="subtask-link">
                      <span class="st-key">${{st.key}}</span>
                      <span class="st-summary">${{st.summary}}</span>
                    </a>
                    <span class="status-badge ${{badgeClass}}">${{st.status}}</span>
                  </li>
                `;
              }}).join('')}}
            </ul>
          `;
          container.appendChild(card);
        }});
      }} else if (currentTab === 'zero') {{
        zeroData.filter(item => {{
          const colMatch = currentFilter === 'ALL' || item.column === currentFilter;
          const qMatch = item.key.toLowerCase().includes(q) || item.title.toLowerCase().includes(q);
          return colMatch && qMatch;
        }}).forEach(item => {{
          const colClass = item.column === 'Prioritized' ? 'col-prioritized' : 'col-wip';
          const card = document.createElement('div');
          card.className = `ticket-card ${{colClass}}`;
          card.innerHTML = `
            <div class="ticket-header">
              <div class="key-group">
                <a href="{JIRA_BASE_URL}/browse/${{item.key}}" target="_blank" class="ticket-key">${{item.key}}</a>
                <button class="copy-btn" onclick="copyKey('${{item.key}}', event)" title="Copy Key">📋</button>
              </div>
              <span class="col-pill">${{item.column}}</span>
            </div>
            <div class="ticket-title">${{item.title}}</div>
            <div style="margin-top: auto; padding-top: 12px;">
              <span class="badge-zero">⚠️ Needs Task Breakdown (0 subtasks in Jira)</span>
            </div>
          `;
          container.appendChild(card);
        }});
      }} else if (currentTab === 'signoff') {{
        activeData.filter(item => item.has_signoff).forEach(item => {{
          const colClass = item.column === 'Prioritized' ? 'col-prioritized' : 'col-wip';
          const signoffs = item.subtasks.filter(st => st.summary.toLowerCase().includes('signoff'));
          const card = document.createElement('div');
          card.className = `ticket-card ${{colClass}}`;
          card.innerHTML = `
            <div class="ticket-header">
              <div class="key-group">
                <a href="{JIRA_BASE_URL}/browse/${{item.key}}" target="_blank" class="ticket-key">${{item.key}}</a>
                <button class="copy-btn" onclick="copyKey('${{item.key}}', event)" title="Copy Key">📋</button>
              </div>
              <div class="badge-group">
                <span class="col-pill">${{item.column}}</span>
                <span class="signoff-pill">🏁 Signoff Pending</span>
              </div>
            </div>
            <div class="ticket-title">${{item.title}}</div>
            ${{signoffs.map(s => `
              <div style="background: rgba(0,0,0,0.18); padding: 10px 14px; border-radius: 8px; border: 1px solid var(--border); margin-top: 10px; display: flex; justify-content: space-between; align-items: center;">
                <a href="{JIRA_BASE_URL}/browse/${{s.key}}" target="_blank" style="color: var(--accent); font-weight: 600; font-family: var(--font-mono); font-size: 0.85rem; text-decoration: none;">${{s.key}}: ${{s.summary}}</a>
                <span class="status-badge status-signoff">${{s.status}}</span>
              </div>
            `).join('')}}
          `;
          container.appendChild(card);
        }});
      }}
    }}

    searchInput.addEventListener('input', render);
    render();
  </script>
</body>
</html>
"""
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write(html_content)
    print(f"\n✅ Modern Release Dashboard generated successfully: {OUTPUT_FILE}")

def main():
    print("Starting EDSIE Release Dashboard fetch from Jira...")
    active_items, zero_items = process_data()
    print(f"\nSummary: {len(active_items)} active initiatives, {len(zero_items)} zero-subtask tickets.")
    generate_html(active_items, zero_items)

if __name__ == "__main__":
    main()
