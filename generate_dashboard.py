#!/usr/bin/env python3
"""
EDSIE Release Dashboard Generator
Connects to Canadian Tire Jira using /rest/api/3/search/jql,
reconciles parent work items and subtasks, and outputs index.html with top KPI summary tiles.
"""

import os
import json
import base64
import datetime
import urllib.request
import urllib.parse
from typing import List, Dict, Any

# ---------------------------------------------------------
# Configuration & Credentials
# ---------------------------------------------------------
JIRA_BASE_URL = os.getenv("JIRA_BASE_URL", "https://canadian-tire.atlassian.net").rstrip("/")
JIRA_USER_EMAIL = os.getenv("JIRA_USER_EMAIL")
JIRA_API_TOKEN = os.getenv("JIRA_API_TOKEN")

OUTPUT_FILE = os.getenv("OUTPUT_FILE", "index.html")
DASHBOARD_OWNER = os.getenv("DASHBOARD_OWNER", "Rashmi Kerimath")

# JQL Queries
# Status 10700: Prioritized (Ready for QA)
# Status 10800: Work In Progress (In QA)
JQL_PARENTS = (
    'project = EDSIE AND status in (10700, 10800) '
    'AND issuetype not in subTaskIssueTypes() ORDER BY updated DESC'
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
        "User-Agent": "ReleaseDashboardGenerator/1.0"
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
                "subtasks": [
                    {"key": s["key"], "summary": s["summary"], "status": s["status"]}
                    for s in pending_st_sorted
                ]
            })

    active_items.sort(key=lambda x: x["pending"], reverse=True)
    return active_items, zero_subtask_items

def generate_html(active_items: List[Dict], zero_items: List[Dict]):
    """Generates the interactive standalone HTML Release Dashboard with top KPI summary tiles."""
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
    total_done_st = sum(i["done"] for i in active_items)

    total_signoffs = sum(
        1 for i in active_items
        for s in i["subtasks"] if "signoff" in s["summary"].lower()
    )

    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Release Dashboard - EDSIE Board 2734</title>
  <style>
    :root {{
      --bg: #0b1120;
      --card-bg: #1e293b;
      --card-border: #334155;
      --accent: #38bdf8;
      --text: #f8fafc;
      --text-muted: #94a3b8;
      --btn-bg: #1e293b;
      --badge-todo: #f59e0b;
      --badge-inprogress: #3b82f6;
      --badge-signoff: #ec4899;
      --badge-zero: #ef4444;
      --done-bar: #10b981;
    }}
    body.light-theme {{
      --bg: #f1f5f9;
      --card-bg: #ffffff;
      --card-border: #cbd5e1;
      --accent: #0284c7;
      --text: #0f172a;
      --text-muted: #64748b;
      --btn-bg: #e2e8f0;
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      background: var(--bg);
      color: var(--text);
      padding: 24px;
      line-height: 1.5;
      transition: background 0.2s, color 0.2s;
    }}
    header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 24px;
      border-bottom: 1px solid var(--card-border);
      padding-bottom: 16px;
      flex-wrap: wrap;
      gap: 16px;
    }}
    h1 {{ font-size: 1.75rem; font-weight: 700; }}
    .header-actions {{ display: flex; gap: 8px; }}
    .icon-btn {{
      background: var(--btn-bg);
      border: 1px solid var(--card-border);
      color: var(--text);
      padding: 8px 12px;
      border-radius: 6px;
      cursor: pointer;
      font-weight: 600;
      font-size: 0.85rem;
      transition: all 0.15s ease;
    }}
    .icon-btn:hover {{
      border-color: var(--accent);
      color: var(--accent);
    }}
    .kpi-row {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 16px;
      margin-bottom: 24px;
    }}
    .kpi-card {{
      background: var(--card-bg);
      border: 1px solid var(--card-border);
      border-radius: 10px;
      padding: 18px 20px;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
    }}
    .kpi-title {{
      font-size: 0.75rem;
      font-weight: 700;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: var(--text-muted);
      margin-bottom: 10px;
    }}
    .kpi-val {{
      font-size: 2.25rem;
      font-weight: 800;
      line-height: 1.1;
      margin-bottom: 8px;
    }}
    .kpi-val.total-scope {{ color: #f8fafc; }}
    body.light-theme .kpi-val.total-scope {{ color: #0f172a; }}
    .kpi-val.pending-tickets {{ color: #38bdf8; }}
    .kpi-val.pending-subtasks {{ color: #f59e0b; }}
    .kpi-val.zero-triage {{ color: #ef4444; }}
    .kpi-subtext {{
      font-size: 0.82rem;
      color: var(--text-muted);
      font-weight: 500;
    }}
    .nav-tabs {{
      display: flex;
      gap: 12px;
      margin-bottom: 20px;
      border-bottom: 1px solid var(--card-border);
      padding-bottom: 12px;
      flex-wrap: wrap;
    }}
    .tab-btn {{
      background: var(--btn-bg);
      border: 1px solid var(--card-border);
      color: var(--text);
      padding: 8px 16px;
      border-radius: 6px;
      cursor: pointer;
      font-weight: 600;
      font-size: 0.9rem;
      display: flex;
      align-items: center;
      gap: 8px;
    }}
    .tab-btn.active {{
      background: var(--accent);
      color: #0f172a;
      border-color: var(--accent);
    }}
    .tab-badge {{
      font-size: 0.75rem;
      padding: 2px 7px;
      border-radius: 10px;
      background: rgba(0,0,0,0.25);
      color: inherit;
    }}
    .controls {{
      display: flex;
      gap: 12px;
      margin-bottom: 20px;
      flex-wrap: wrap;
    }}
    input[type="text"], select {{
      padding: 10px 14px;
      background: var(--card-bg);
      border: 1px solid var(--card-border);
      color: var(--text);
      border-radius: 8px;
      font-size: 0.9rem;
    }}
    input[type="text"] {{ flex: 1; min-width: 250px; }}
    .grid-view {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(420px, 1fr));
      gap: 16px;
    }}
    .row-view {{
      display: flex;
      flex-direction: column;
      gap: 12px;
    }}
    .ticket-card {{
      background: var(--card-bg);
      border: 1px solid var(--card-border);
      border-radius: 10px;
      padding: 16px;
      display: flex;
      flex-direction: column;
    }}
    .ticket-header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 8px;
    }}
    .ticket-key {{
      color: var(--accent);
      text-decoration: none;
      font-weight: 700;
      font-size: 1.05rem;
    }}
    .ticket-key:hover {{ text-decoration: underline; }}
    .ticket-col {{
      font-size: 0.75rem;
      padding: 3px 8px;
      border-radius: 4px;
      background: var(--btn-bg);
      color: var(--text);
      font-weight: 600;
    }}
    .ticket-title {{ font-weight: 600; margin-bottom: 12px; font-size: 0.95rem; }}
    .progress-wrap {{ margin-bottom: 12px; }}
    .progress-bar {{
      height: 8px;
      background: rgba(0,0,0,0.2);
      border-radius: 4px;
      overflow: hidden;
      margin-top: 4px;
    }}
    .progress-fill {{ height: 100%; background: var(--done-bar); }}
    .progress-text {{
      display: flex;
      justify-content: space-between;
      font-size: 0.8rem;
      color: var(--text-muted);
    }}
    .subtasks-toggle {{
      background: var(--btn-bg);
      border: 1px solid var(--card-border);
      color: var(--accent);
      padding: 8px 12px;
      border-radius: 6px;
      cursor: pointer;
      font-size: 0.85rem;
      font-weight: 600;
      display: flex;
      justify-content: space-between;
      align-items: center;
      user-select: none;
    }}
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
    .subtask-item {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      background: rgba(0,0,0,0.15);
      padding: 6px 10px;
      border-radius: 6px;
      font-size: 0.82rem;
      border: 1px solid var(--card-border);
    }}
    .subtask-item a {{ color: var(--text); text-decoration: none; }}
    .subtask-item a:hover {{ color: var(--accent); }}
    .badge {{
      font-size: 0.7rem;
      padding: 2px 6px;
      border-radius: 4px;
      font-weight: 600;
      white-space: nowrap;
    }}
    .badge-todo {{ background: rgba(245, 158, 11, 0.2); color: var(--badge-todo); }}
    .badge-inprogress {{ background: rgba(59, 130, 246, 0.2); color: var(--badge-inprogress); }}
    .badge-signoff {{ background: rgba(236, 72, 153, 0.2); color: var(--badge-signoff); }}
    .badge-zero {{ background: rgba(239, 68, 68, 0.2); color: var(--badge-zero); }}
    footer {{
      margin-top: 36px;
      padding-top: 16px;
      border-top: 1px solid var(--card-border);
      text-align: center;
      color: var(--text-muted);
      font-size: 0.85rem;
    }}
  </style>
</head>
<body>

  <header>
    <div>
      <h1>Release Dashboard</h1>
      <p style="color: var(--text-muted); font-size: 0.9rem;">DNA Prioritization Board (Board 2734)</p>
    </div>
    <div class="header-actions">
      <button class="icon-btn" id="viewToggle" onclick="toggleView()">☰ Row View</button>
      <button class="icon-btn" onclick="toggleTheme()">☀️ / 🌙 Theme</button>
    </div>
  </header>

  <div class="kpi-row">
    <div class="kpi-card">
      <div class="kpi-title">TOTAL BOARD SCOPE</div>
      <div class="kpi-val total-scope">{total_scope}</div>
      <div class="kpi-subtext">{total_prioritized} Prioritized • {total_wip} Work In Progress</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-title">TICKETS WITH PENDING WORK</div>
      <div class="kpi-val pending-tickets">{active_count}</div>
      <div class="kpi-subtext">{active_prioritized} Prioritized • {active_wip} Work In Progress</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-title">TOTAL PENDING SUBTASKS</div>
      <div class="kpi-val pending-subtasks">{total_pending_st}</div>
      <div class="kpi-subtext">Across all active parent items ({total_done_st} Done)</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-title">ZERO SUBTASK TRIAGE</div>
      <div class="kpi-val zero-triage">{zero_count}</div>
      <div class="kpi-subtext">{zero_prioritized} Prioritized • {zero_wip} WIP (Needs Breakdown)</div>
    </div>
  </div>

  <div class="nav-tabs">
    <button class="tab-btn active" onclick="setTab('active', event)">
      📋 Active Items with Subtasks <span class="tab-badge">{len(active_items)}</span>
    </button>
    <button class="tab-btn" onclick="setTab('zero', event)">
      🚨 Zero-Subtask Triage <span class="tab-badge">{len(zero_items)}</span>
    </button>
    <button class="tab-btn" onclick="setTab('signoff', event)">
      🏁 Signoff Watchlist <span class="tab-badge">{total_signoffs}</span>
    </button>
  </div>

  <div class="controls">
    <input type="text" id="searchInput" placeholder="Search parent key, title, or subtask table name...">
    <select id="columnFilter">
      <option value="ALL">All Columns</option>
      <option value="Work In Progress">Work In Progress</option>
      <option value="Prioritized">Prioritized</option>
    </select>
    <button class="icon-btn" onclick="toggleAllSubtasks(true)">⏬ Expand All</button>
    <button class="icon-btn" onclick="toggleAllSubtasks(false)">⏫ Collapse All</button>
  </div>

  <div class="grid-view" id="container"></div>

  <footer>
    Owner: {DASHBOARD_OWNER} &nbsp;|&nbsp; Last updated on: {timestamp_str}
  </footer>

  <script>
    const activeData = {active_json};
    const zeroData = {zero_json};

    let currentTab = 'active';
    let isGridView = true;
    const container = document.getElementById('container');
    const searchInput = document.getElementById('searchInput');
    const columnFilter = document.getElementById('columnFilter');

    function setTab(tab, e) {{
      currentTab = tab;
      document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
      e.currentTarget.classList.add('active');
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
    }}

    function toggleDropdown(key) {{
      const el = document.getElementById(`list-${{key}}`);
      if (!el) return;
      el.style.display = (el.style.display === 'none' || el.style.display === '') ? 'flex' : 'none';
    }}

    function render() {{
      const q = searchInput.value.toLowerCase();
      const col = columnFilter.value;
      container.innerHTML = '';

      if (currentTab === 'active') {{
        activeData.filter(item => {{
          const colMatch = col === 'ALL' || item.column === col;
          const qMatch = item.key.toLowerCase().includes(q) ||
                         item.title.toLowerCase().includes(q) ||
                         item.subtasks.some(st => st.summary.toLowerCase().includes(q) || st.key.toLowerCase().includes(q));
          return colMatch && qMatch;
        }}).forEach(item => {{
          const pct = Math.round((item.done / item.total) * 100);
          const card = document.createElement('div');
          card.className = 'ticket-card';
          card.innerHTML = `
            <div class="ticket-header">
              <a href="{JIRA_BASE_URL}/browse/${{item.key}}" target="_blank" class="ticket-key">${{item.key}}</a>
              <span class="ticket-col">${{item.column}}</span>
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
              <span>View All Pending Subtasks (${{item.subtasks.length}})</span>
              <span>▼</span>
            </div>
            <ul class="subtask-list" id="list-${{item.key}}">
              ${{item.subtasks.map(st => {{
                let badgeClass = 'badge-todo';
                if (st.status === 'IN PROGRESS') badgeClass = 'badge-inprogress';
                if (st.summary.toLowerCase().includes('signoff')) badgeClass = 'badge-signoff';
                return `
                  <li class="subtask-item">
                    <a href="{JIRA_BASE_URL}/browse/${{st.key}}" target="_blank"><strong>${{st.key}}</strong>: ${{st.summary}}</a>
                    <span class="badge ${{badgeClass}}">${{st.status}}</span>
                  </li>
                `;
              }}).join('')}}
            </ul>
          `;
          container.appendChild(card);
        }});
      }} else if (currentTab === 'zero') {{
        zeroData.filter(item => {{
          const colMatch = col === 'ALL' || item.column === col;
          const qMatch = item.key.toLowerCase().includes(q) || item.title.toLowerCase().includes(q);
          return colMatch && qMatch;
        }}).forEach(item => {{
          const card = document.createElement('div');
          card.className = 'ticket-card';
          card.innerHTML = `
            <div class="ticket-header">
              <a href="{JIRA_BASE_URL}/browse/${{item.key}}" target="_blank" class="ticket-key">${{item.key}}</a>
              <span class="ticket-col">${{item.column}}</span>
            </div>
            <div class="ticket-title">${{item.title}}</div>
            <div style="margin-top: auto; padding-top: 12px;">
              <span class="badge badge-zero">⚠️ Needs Task Breakdown (0 subtasks in Jira)</span>
            </div>
          `;
          container.appendChild(card);
        }});
      }} else if (currentTab === 'signoff') {{
        activeData.filter(item => item.subtasks.some(st => st.summary.toLowerCase().includes('signoff'))).forEach(item => {{
          const signoffs = item.subtasks.filter(st => st.summary.toLowerCase().includes('signoff'));
          const card = document.createElement('div');
          card.className = 'ticket-card';
          card.innerHTML = `
            <div class="ticket-header">
              <a href="{JIRA_BASE_URL}/browse/${{item.key}}" target="_blank" class="ticket-key">${{item.key}}</a>
              <span class="ticket-col">${{item.column}}</span>
            </div>
            <div class="ticket-title">${{item.title}}</div>
            ${{signoffs.map(s => `
              <div style="background: rgba(0,0,0,0.15); padding: 10px; border-radius: 6px; border: 1px solid var(--card-border); margin-top: 8px;">
                <div style="font-size: 0.8rem; color: var(--text-muted);">Signoff Work Item:</div>
                <a href="{JIRA_BASE_URL}/browse/${{s.key}}" target="_blank" style="color: var(--accent); font-weight: 600;">${{s.key}}: ${{s.summary}}</a>
                <span class="badge badge-signoff" style="margin-left: 8px;">${{s.status}}</span>
              </div>
            `).join('')}}
          `;
          container.appendChild(card);
        }});
      }}
    }}

    searchInput.addEventListener('input', render);
    columnFilter.addEventListener('change', render);
    render();
  </script>
</body>
</html>
"""
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write(html_content)
    print(f"\n✅ Dashboard generated successfully: {OUTPUT_FILE}")

def main():
    print("Starting EDSIE Release Dashboard fetch from Jira...")
    active_items, zero_items = process_data()
    print(f"\nSummary: {len(active_items)} active initiatives, {len(zero_items)} zero-subtask tickets.")
    generate_html(active_items, zero_items)

if __name__ == "__main__":
    main()
