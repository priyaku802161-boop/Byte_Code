/* ==========================================================================
   TimeOptima — College Automatic Timetable Management System (Frontend)
   100% live SQLite / FastAPI v2 integration. Zero hardcoded statistics.
   ========================================================================== */

const API_BASE =
  (window.location.port === "8000" && window.location.protocol.startsWith("http"))
    ? window.location.origin
    : (!window.location.protocol.startsWith("http") || window.location.hostname === "127.0.0.1" || window.location.hostname === "localhost")
      ? "http://127.0.0.1:8000"
      : window.location.origin;
const ALL_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

const state = {
  token: localStorage.getItem("timeoptima_token") || "",
  username: localStorage.getItem("timeoptima_user") || "",
  currentView: "dashboard",
  searchQuery: "",
  dashboard: null,
  alerts: [],
  // Timetable viewer state
  versions: [],
  selectedVersionId: null,
  currentTimetable: null,
  ttFilterDepartment: "",
  ttFilterSemester: "",
  ttFilterSection: "",
  ttFilterTeacher: "",
  ttFilterRoom: "",
  ttMobileDay: "",
  undoStack: [],
  redoStack: [],
  // Wizard state
  wizardStep: 1,
  wizardDraft: null,
  activeJobId: null,
  // Cached lists for modals/dropdowns
  cache: {
    teachers: [],
    subjects: [],
    departments: [],
    programs: [],
    semesters: [],
    sections: [],
    rooms: [],
    timeslots: [],
    config: null,
  },
};

// ==========================================================================
// Core Utilities & HTTP Helper
// ==========================================================================
function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function showToast(message, type = "info") {
  const c = document.getElementById("toastContainer");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  c.appendChild(el);
  setTimeout(() => el.remove(), 3800);
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
  if (options.body && !(options.body instanceof FormData) && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const resp = await fetch(`${API_BASE}${path}`, { ...options, headers });
  if (resp.status === 401) {
    forceLogout();
    throw new Error("Session expired. Please sign in again.");
  }
  if (options.rawResponse) return resp;
  const text = await resp.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { detail: text }; }
  if (!resp.ok) {
    const err = new Error(typeof data?.detail === "string" ? data.detail : (data?.detail?.message || data?.message || `Request failed (${resp.status})`));
    err.detail = data?.detail;
    err.status = resp.status;
    throw err;
  }
  return data;
}

function openModal(title, html) {
  document.getElementById("modalTitle").textContent = title;
  document.getElementById("modalBody").innerHTML = html;
  document.getElementById("modalBackdrop").classList.remove("hidden");
}

function closeModal() {
  document.getElementById("modalBackdrop").classList.add("hidden");
}

function toggleSidebarCollapse() {
  document.getElementById("sidebar").classList.toggle("collapsed");
}

function toggleMobileSidebar() {
  document.getElementById("sidebar").classList.toggle("mobile-open");
  document.getElementById("sidebarBackdrop").classList.toggle("open");
}

function toggleNotifications() {
  document.getElementById("notifPopover").classList.toggle("hidden");
}

function statusBadge(status) {
  const s = (status || "DRAFT").toUpperCase();
  const map = {
    PUBLISHED: "badge-success",
    APPROVED: "badge-primary",
    VALIDATED: "badge-success",
    DRAFT: "badge-warning",
    ARCHIVED: "badge-neutral",
    OPTIMAL: "badge-success",
    FEASIBLE: "badge-primary",
    INFEASIBLE: "badge-error",
    COMPLETED: "badge-success",
    RUNNING: "badge-primary",
    PENDING: "badge-warning",
    FAILED: "badge-error",
  };
  return `<span class="badge ${map[s] || "badge-neutral"}">${esc(s)}</span>`;
}

// ==========================================================================
// Landing Page & Authentication
// ==========================================================================
function showLandingScreen() {
  document.getElementById("landingScreen")?.classList.remove("hidden");
  document.getElementById("authScreen").classList.add("hidden");
  document.getElementById("appShell").classList.add("hidden");
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function showAuthScreen() {
  document.getElementById("landingScreen")?.classList.add("hidden");
  document.getElementById("appShell").classList.add("hidden");
  document.getElementById("authScreen").classList.remove("hidden");
  document.getElementById("loginUsername")?.focus();
}

function switchLandingPreview(tab) {
  const isTt = tab !== "analytics";
  document.getElementById("lpTabTimetable")?.classList.toggle("active", isTt);
  document.getElementById("lpTabAnalytics")?.classList.toggle("active", !isTt);
  document.getElementById("lpPaneTimetable")?.classList.toggle("hidden", !isTt);
  document.getElementById("lpPaneAnalytics")?.classList.toggle("hidden", isTt);
}

async function initApp() {
  if (state.token) {
    try {
      const v = await api("/api/auth/verify");
      state.username = v.username;
      showAppShell();
      return;
    } catch {
      state.token = "";
      state.username = "";
      localStorage.removeItem("timeoptima_token");
      localStorage.removeItem("timeoptima_user");
    }
  }
  showLandingScreen();
}

async function handleLogin(e) {
  e.preventDefault();
  const username = document.getElementById("loginUsername").value.trim();
  const password = document.getElementById("loginPassword").value;
  const errEl = document.getElementById("loginError");
  const btn = document.getElementById("loginBtn");
  errEl.classList.add("hidden");
  btn.disabled = true;
  try {
    const res = await fetch(`${API_BASE}/api/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Invalid credentials");
    state.token = data.token;
    state.username = data.username;
    localStorage.setItem("timeoptima_token", state.token);
    localStorage.setItem("timeoptima_user", state.username);
    showAppShell();
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  } finally {
    btn.disabled = false;
  }
}

async function handleLogout() {
  try { await api("/api/logout", { method: "POST" }); } catch {}
  state.token = "";
  state.username = "";
  localStorage.removeItem("timeoptima_token");
  localStorage.removeItem("timeoptima_user");
  showLandingScreen();
}

function forceLogout() {
  state.token = "";
  state.username = "";
  localStorage.removeItem("timeoptima_token");
  localStorage.removeItem("timeoptima_user");
  showAuthScreen();
}

function showAppShell() {
  document.getElementById("landingScreen")?.classList.add("hidden");
  document.getElementById("authScreen").classList.add("hidden");
  document.getElementById("appShell").classList.remove("hidden");
  document.getElementById("headerUsername").textContent = state.username || "admin@college.edu";
  document.getElementById("userAvatar").textContent = (state.username || "A")[0].toUpperCase();
  navigate("dashboard");
}

// ==========================================================================
// Navigation & Global Search
// ==========================================================================
function handleGlobalSearch(q) {
  state.searchQuery = q.trim().toLowerCase();
  const searchableViews = ["teachers", "subjects", "departments", "programs", "semesters", "sections", "rooms", "timeslots"];
  if (searchableViews.includes(state.currentView)) {
    renderView(state.currentView);
  }
}

async function navigate(view) {
  state.currentView = view;
  document.querySelectorAll(".nav-item").forEach((b) => {
    b.classList.toggle("active", b.dataset.view === view);
  });
  document.getElementById("sidebar").classList.remove("mobile-open");
  document.getElementById("sidebarBackdrop").classList.remove("open");
  await renderView(view);
}

async function renderView(view) {
  const main = document.getElementById("mainContent");
  main.innerHTML = `<div class="card"><div class="loading-state"><i class="fa-solid fa-spinner fa-spin"></i> Loading workspace...</div></div>`;
  try {
    switch (view) {
      case "dashboard": return await renderDashboard();
      case "timetable": return await renderTimetableView();
      case "wizard": return await renderWizard();
      case "teachers": return await renderTeachers();
      case "subjects": return await renderSubjects();
      case "departments": return await renderDepartments();
      case "programs": return await renderPrograms();
      case "semesters": return await renderSemesters();
      case "sections": return await renderSections();
      case "rooms": return await renderRooms();
      case "timeslots": return await renderTimeslots();
      case "availability": return await renderAvailability();
      case "configuration": return await renderConfiguration();
      case "reports": return await renderReports();
      case "settings": return await renderSettings();
      default: return await renderDashboard();
    }
  } catch (err) {
    main.innerHTML = `<div class="card"><div class="alert-item error"><strong>Error loading view:</strong> ${esc(err.message)}</div></div>`;
  }
}

function updateTopbarMeta(dash) {
  if (!dash) return;
  if (dash.institution?.name) {
    document.getElementById("topInstitutionName").textContent = dash.institution.name;
  }
  const aySel = document.getElementById("topAcademicYear");
  if (dash.academic_years?.length) {
    aySel.innerHTML = dash.academic_years.map((ay) => `<option value="${esc(ay.name)}" ${ay.is_active ? "selected" : ""}>${esc(ay.name)}</option>`).join("");
  }
  state.alerts = dash.alerts || [];
  const errCount = state.alerts.filter((a) => a.severity === "ERROR" || a.severity === "WARNING").length;
  const badge = document.getElementById("notifBadge");
  badge.textContent = String(errCount);
  badge.classList.toggle("hidden", errCount === 0);

  const notifList = document.getElementById("notifList");
  notifList.innerHTML = state.alerts.length
    ? state.alerts.map((a) => `
      <div class="alert-item ${(a.severity || "info").toLowerCase()}">
        <strong>${esc(a.conflict_type || "Notice")}</strong>
        <div>${esc(a.description)}</div>
        ${a.suggestion ? `<div style="color:var(--text-secondary); margin-top:4px;">Tip: ${esc(a.suggestion)}</div>` : ""}
      </div>`).join("")
    : `<p style="color:var(--text-secondary); font-size:13px;">No scheduling alerts. Everything looks healthy.</p>`;
}

// ==========================================================================
// 1. DASHBOARD VIEW
// ==========================================================================
function workloadStatusBadge(status) {
  const map = {
    Overloaded: "badge-error",
    "High Load": "badge-warning",
    Balanced: "badge-success",
    Unassigned: "badge-neutral",
  };
  return `<span class="badge ${map[status] || "badge-neutral"}">${esc(status || "Unassigned")}</span>`;
}

function openVersionFromDashboard(versionId) {
  if (!versionId) return;
  state.selectedVersionId = Number(versionId);
  state.undoStack = [];
  state.redoStack = [];
  navigate("timetable");
}

async function downloadVersionExport(versionId, kind, mode = "section") {
  if (!versionId) return;
  const prev = state.selectedVersionId;
  state.selectedVersionId = Number(versionId);
  try {
    await downloadExport(kind, mode);
  } finally {
    state.selectedVersionId = prev;
  }
}

async function renderDashboard() {
  const dash = await api("/api/v2/dashboard");
  state.dashboard = dash;
  updateTopbarMeta(dash);
  const s = dash.stats || {};
  const ctx = dash.stats_context || {};
  const activeV = dash.active_version || null;

  const kpis = [
    {
      label: "Total Teachers",
      val: s.teachers ?? 0,
      meta: `${ctx.assigned_teachers ?? 0} assigned to courses`,
      icon: "fa-chalkboard-user",
      view: "teachers",
    },
    {
      label: "Total Subjects",
      val: s.subjects ?? 0,
      meta: `${ctx.theory_subjects ?? 0} theory · ${ctx.practical_subjects ?? 0} practical`,
      icon: "fa-book-open",
      view: "subjects",
    },
    {
      label: "Total Sections",
      val: s.sections ?? 0,
      meta: `${s.departments ?? 0} dept · ${s.semesters ?? 0} semesters`,
      icon: "fa-users-rectangle",
      view: "sections",
    },
    {
      label: "Classrooms",
      val: s.classrooms ?? 0,
      meta: `${ctx.classroom_seats ?? 0} total seats`,
      icon: "fa-door-open",
      view: "rooms",
    },
    {
      label: "Laboratories",
      val: s.laboratories ?? 0,
      meta: `${ctx.lab_seats ?? 0} lab workstations`,
      icon: "fa-flask",
      view: "rooms",
    },
    {
      label: "Generated Timetables",
      val: s.timetables ?? 0,
      meta: `${ctx.published_timetables ?? 0} published · ${activeV ? `v${activeV.version_number} ${activeV.status}` : "None active"}`,
      icon: "fa-table-cells",
      view: "timetable",
    },
  ];

  const roomList = dash.room_utilization || [];
  const roomRows = roomList.length
    ? `<div class="metric-list">${roomList.slice(0, 6).map((r) => {
        const avail = r.available_periods ?? Math.max(0, (r.weekly_capacity || 0) - (r.scheduled_periods || 0));
        const fillCls = r.utilization_pct >= 90 ? "error" : (r.utilization_pct >= 75 ? "warning" : "");
        const isLab = (r.room_type || "").toLowerCase().includes("lab");
        return `
          <div class="metric-row">
            <div class="metric-row-top">
              <div class="metric-row-title">
                <span>${esc(r.room_id)}</span>
                <span class="badge ${isLab ? "badge-lab" : "badge-neutral"}">${esc(r.room_type)}</span>
              </div>
              <div class="metric-row-meta">
                <strong>${r.utilization_pct}%</strong>
              </div>
            </div>
            <div class="progress-track"><div class="progress-fill ${fillCls}" style="width:${Math.min(100, r.utilization_pct)}%"></div></div>
            <div class="metric-row-sub">
              <span>Booked: <strong>${r.scheduled_periods}</strong> periods</span>
              <span>Available: <strong>${avail}</strong> of ${r.weekly_capacity} periods</span>
            </div>
          </div>`;
      }).join("")}</div>`
    : `<div class="empty-state">
        <i class="fa-solid fa-door-open"></i>
        <h4>No room utilization data yet</h4>
        <p>Generate a timetable to track classroom and lab occupancy.</p>
      </div>`;

  const teacherList = dash.teacher_workload || [];
  const teacherRows = teacherList.length
    ? `<div class="metric-list">${teacherList.slice(0, 6).map((t) => {
        const isOver = t.status === "Overloaded" || t.scheduled > t.capacity;
        const fillCls = isOver ? "error" : (t.load_pct >= 85 ? "warning" : "success");
        return `
          <div class="metric-row ${isOver ? "overloaded" : ""}">
            <div class="metric-row-top">
              <div class="metric-row-title">
                ${isOver ? `<i class="fa-solid fa-triangle-exclamation" style="color:var(--error); font-size:12px;"></i>` : ""}
                <span>${esc(t.teacher)}</span>
                ${workloadStatusBadge(t.status)}
              </div>
              <div class="metric-row-meta">
                <span>${t.scheduled} / ${t.capacity} periods</span>
                <strong>${t.load_pct}%</strong>
              </div>
            </div>
            <div class="progress-track"><div class="progress-fill ${fillCls}" style="width:${Math.min(100, t.load_pct)}%"></div></div>
          </div>`;
      }).join("")}</div>`
    : `<div class="empty-state">
        <i class="fa-solid fa-chalkboard-user"></i>
        <h4>No teacher workload data yet</h4>
        <p>Assign subjects to teachers and generate a timetable to monitor load.</p>
      </div>`;

  const recentList = dash.recent_generations || [];
  const recentGensHtml = recentList.length
    ? `<div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>Date</th>
              <th>Academic Year</th>
              <th>Department</th>
              <th>Solver</th>
              <th>Sessions</th>
              <th>Conflicts</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            ${recentList.map((j) => `
              <tr>
                <td class="tnum" style="white-space:nowrap;">${esc((j.created_at || "").replace("T", " ").slice(0, 16))}</td>
                <td class="tnum">${esc(j.academic_year || "-")}</td>
                <td>${esc(j.department || "All Departments")}</td>
                <td>${statusBadge(j.solver_status || j.status)}</td>
                <td class="tnum"><strong>${j.scheduled_sessions ?? 0}</strong></td>
                <td class="tnum">${j.conflict_count > 0 ? `<span class="badge badge-error">${j.conflict_count}</span>` : `<span class="badge badge-neutral">0</span>`}</td>
                <td style="white-space:nowrap;">
                  ${j.version_id ? `
                    <button class="btn btn-xs" title="View Timetable" onclick="openVersionFromDashboard(${j.version_id})"><i class="fa-solid fa-eye"></i> View</button>
                    <button class="btn btn-xs btn-ghost" title="Download PDF" onclick="downloadVersionExport(${j.version_id}, 'pdf', 'section')"><i class="fa-solid fa-file-pdf"></i></button>
                    <button class="btn btn-xs btn-ghost" title="Download Excel" onclick="downloadVersionExport(${j.version_id}, 'excel')"><i class="fa-solid fa-file-excel"></i></button>
                  ` : `<span style="color:var(--text-muted); font-size:11.5px;">—</span>`}
                </td>
              </tr>`).join("")}
          </tbody>
        </table>
      </div>`
    : `<div class="empty-state">
        <i class="fa-solid fa-clock-rotate-left"></i>
        <h4>No timetable generations yet</h4>
        <p>Run the generation wizard to create your first conflict-free schedule.</p>
        <button class="btn btn-primary btn-sm" onclick="navigate('wizard')"><i class="fa-solid fa-wand-magic-sparkles"></i> Generate Timetable</button>
      </div>`;

  const rawAlerts = dash.alerts || [];
  let alertsHtml = "";
  if (rawAlerts.length) {
    alertsHtml = rawAlerts.slice(0, 6).map((a) => {
      const sev = (a.severity || "info").toLowerCase();
      const badgeCls = sev === "error" ? "badge-error" : (sev === "warning" ? "badge-warning" : "badge-neutral");
      return `
        <div class="alert-item ${sev}">
          <div class="alert-item-head">
            <strong>${esc((a.conflict_type || "Notice").replace(/_/g, " "))}</strong>
            <span class="badge ${badgeCls}">${esc((a.severity || "INFO").toUpperCase())}</span>
          </div>
          <div>${esc(a.description)}</div>
          ${a.suggestion ? `<div class="alert-item-tip"><i class="fa-solid fa-lightbulb"></i> ${esc(a.suggestion)}</div>` : ""}
        </div>`;
    }).join("");
  } else if (ctx.validation_performed && activeV) {
    alertsHtml = `
      <div class="alert-item success">
        <div class="alert-item-head">
          <strong>Validation Passed</strong>
          <span class="badge badge-success">${esc(activeV.status)}</span>
        </div>
        <div>Timetable v${activeV.version_number} (${esc(activeV.name)}) was validated with zero conflicts.</div>
      </div>`;
  } else {
    alertsHtml = `
      <div class="empty-state">
        <i class="fa-solid fa-shield-halved"></i>
        <h4>No active alerts</h4>
        <p>Run validation on a timetable to inspect conflict checks and approval readiness.</p>
      </div>`;
  }

  document.getElementById("mainContent").innerHTML = `
    <div class="page-header">
      <div>
        <h2>Dashboard</h2>
        <p>${esc(dash.institution?.name || "Institution Overview")} &middot; Active Config v${dash.active_config_version}${activeV ? ` &middot; Active Schedule: v${activeV.version_number} (${esc(activeV.status)})` : ""}</p>
      </div>
      <div class="page-actions">
        <button class="btn" onclick="navigate('timetable')"><i class="fa-solid fa-table-cells"></i> View Timetable</button>
        <button class="btn btn-primary" onclick="navigate('wizard')"><i class="fa-solid fa-wand-magic-sparkles"></i> Generate Timetable</button>
      </div>
    </div>

    <div class="kpi-grid">
      ${kpis.map((k) => `
        <div class="kpi-card" onclick="navigate('${k.view}')">
          <div class="kpi-top">
            <span class="kpi-label">${k.label}</span>
            <span class="kpi-icon"><i class="fa-solid ${k.icon}"></i></span>
          </div>
          <div class="kpi-value">${k.val}</div>
          <div class="kpi-meta">${esc(k.meta)}</div>
        </div>`).join("")}
    </div>

    <div class="grid-2" style="margin-bottom:16px;">
      <div class="card">
        <div class="card-header">
          <h3 class="card-title">Room Utilization <span class="card-subtitle">(${roomList.length} spaces)</span></h3>
          <button class="btn btn-ghost btn-sm" onclick="navigate('reports')">Full Report <i class="fa-solid fa-arrow-right"></i></button>
        </div>
        ${roomRows}
      </div>
      <div class="card">
        <div class="card-header">
          <h3 class="card-title">Teacher Workload Overview <span class="card-subtitle">(weekly periods)</span></h3>
          <button class="btn btn-ghost btn-sm" onclick="navigate('teachers')">Manage Teachers <i class="fa-solid fa-arrow-right"></i></button>
        </div>
        ${teacherRows}
      </div>
    </div>

    <div class="dashboard-bottom-grid">
      <div class="card">
        <div class="card-header">
          <h3 class="card-title">Recent Generations</h3>
          <button class="btn btn-ghost btn-sm" onclick="navigate('timetable')">All Versions</button>
        </div>
        ${recentGensHtml}
      </div>
      <div class="card">
        <div class="card-header">
          <h3 class="card-title">Scheduling Alerts</h3>
          ${rawAlerts.length ? `<span class="badge badge-warning">${rawAlerts.length}</span>` : ""}
        </div>
        ${alertsHtml}
      </div>
    </div>
  `;
}

// ==========================================================================
// 2. TIMETABLE VISUALIZATION, MANUAL EDITING, LIFECYCLE & EXPORTS
// ==========================================================================
async function renderTimetableView() {
  state.versions = await api("/api/v2/timetables");
  if (!state.versions.length) {
    document.getElementById("mainContent").innerHTML = `
      <div class="page-header"><div><h2>Timetable</h2><p>View, filter, validate, and export generated schedules</p></div></div>
      <div class="card">
        <div class="empty-state" style="padding:48px 20px;">
          <i class="fa-solid fa-calendar-plus" style="font-size:32px; color:var(--primary);"></i>
          <h4>No Timetable Generated Yet</h4>
          <p>Use the guided generation wizard to create your first conflict-free college timetable.</p>
          <button class="btn btn-primary btn-lg" onclick="navigate('wizard')"><i class="fa-solid fa-wand-magic-sparkles"></i> Open Generation Wizard</button>
        </div>
      </div>`;
    return;
  }

  if (!state.selectedVersionId || !state.versions.some((v) => v.id === state.selectedVersionId)) {
    const pub = state.versions.find((v) => v.status === "PUBLISHED");
    state.selectedVersionId = pub ? pub.id : state.versions[0].id;
  }

  const [ttData, teachers, rooms] = await Promise.all([
    api(`/api/v2/timetables/${state.selectedVersionId}`),
    api("/api/v2/teachers"),
    api("/api/v2/rooms"),
  ]);
  state.currentTimetable = ttData;
  state.cache.teachers = teachers;
  state.cache.rooms = rooms;

  const v = ttData.version;
  const entries = ttData.entries || [];
  const sections = [...new Set(entries.map((e) => e.section_name).filter(Boolean))].sort();
  const teacherNames = [...new Set(entries.map((e) => e.teacher_name).filter(Boolean))].sort();
  const roomIds = [...new Set(entries.map((e) => e.room_id).filter(Boolean))].sort();
  const depts = [...new Set(entries.map((e) => e.department_name).filter(Boolean))].sort();
  const semesters = [...new Set(entries.map((e) => e.semester_name).filter(Boolean))].sort();

  if (
    !state.ttFilterDepartment &&
    !state.ttFilterSemester &&
    !state.ttFilterSection &&
    !state.ttFilterTeacher &&
    !state.ttFilterRoom &&
    sections.length
  ) {
    state.ttFilterSection = sections[0];
  }
  if (state.ttFilterSection && !sections.includes(state.ttFilterSection)) state.ttFilterSection = "";
  if (state.ttFilterTeacher && !teacherNames.includes(state.ttFilterTeacher)) state.ttFilterTeacher = "";
  if (state.ttFilterRoom && !roomIds.includes(state.ttFilterRoom)) state.ttFilterRoom = "";
  if (state.ttFilterDepartment && !depts.includes(state.ttFilterDepartment)) state.ttFilterDepartment = "";
  if (state.ttFilterSemester && !semesters.includes(state.ttFilterSemester)) state.ttFilterSemester = "";

  const isLocked = v.status === "PUBLISHED" || v.status === "ARCHIVED";

  document.getElementById("mainContent").innerHTML = `
    <div class="page-header">
      <div>
        <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
          <h2>${esc(v.name)}</h2>
          ${statusBadge(v.status)}
          ${statusBadge(v.solver_status)}
        </div>
        <p>Version v${v.version_number} &middot; ${entries.length} scheduled sessions &middot; ${ttData.conflicts.length} conflicts ${isLocked ? "&middot; Read-only (Published/Archived)" : "&middot; Drag or click any class card to edit"}</p>
      </div>
      <div class="page-actions no-print">
        <button class="btn btn-sm" onclick="validateCurrentVersion()"><i class="fa-solid fa-shield-check"></i> Validate</button>
        ${v.status === "VALIDATED" || v.status === "DRAFT" ? `<button class="btn btn-sm btn-primary" onclick="approveCurrentVersion()"><i class="fa-solid fa-check-double"></i> Approve</button>` : ""}
        ${v.status === "APPROVED" ? `<button class="btn btn-sm btn-success" onclick="publishCurrentVersion()"><i class="fa-solid fa-rocket"></i> Publish</button>` : ""}
        ${v.status === "PUBLISHED" ? `<button class="btn btn-sm" onclick="archiveCurrentVersion()"><i class="fa-solid fa-box-archive"></i> Archive</button>` : ""}
        <button class="btn btn-sm" onclick="downloadExport('pdf', 'section')"><i class="fa-solid fa-file-pdf"></i> Class PDF</button>
        <button class="btn btn-sm" onclick="downloadExport('pdf', 'teacher')"><i class="fa-solid fa-file-pdf"></i> Teacher PDF</button>
        <button class="btn btn-sm" onclick="downloadExport('excel')"><i class="fa-solid fa-file-excel"></i> Excel</button>
        <button class="btn btn-sm" onclick="window.print()"><i class="fa-solid fa-print"></i> Print</button>
      </div>
    </div>

    <div class="card">
      <div class="tt-toolbar no-print">
        <div class="tt-filters">
          <div class="tt-filter-field">
            <label>Version</label>
            <select onchange="state.selectedVersionId=Number(this.value); state.undoStack=[]; state.redoStack=[]; renderTimetableView();">
              ${state.versions.map((ver) => `<option value="${ver.id}" ${ver.id === v.id ? "selected" : ""}>v${ver.version_number}: ${esc(ver.name)} [${ver.status}]</option>`).join("")}
            </select>
          </div>
          <div class="tt-filter-field">
            <label>Department</label>
            <select id="ttFDept" onchange="state.ttFilterDepartment=this.value; renderTimetableGridOnly();">
              <option value="">All Departments</option>
              ${depts.map((d) => `<option value="${esc(d)}" ${d === state.ttFilterDepartment ? "selected" : ""}>${esc(d)}</option>`).join("")}
            </select>
          </div>
          <div class="tt-filter-field">
            <label>Semester</label>
            <select id="ttFSem" onchange="state.ttFilterSemester=this.value; renderTimetableGridOnly();">
              <option value="">All Semesters</option>
              ${semesters.map((s) => `<option value="${esc(s)}" ${s === state.ttFilterSemester ? "selected" : ""}>${esc(s)}</option>`).join("")}
            </select>
          </div>
          <div class="tt-filter-field">
            <label>Section</label>
            <select id="ttFSec" onchange="state.ttFilterSection=this.value; renderTimetableGridOnly();">
              <option value="">All Sections</option>
              ${sections.map((s) => `<option value="${esc(s)}" ${s === state.ttFilterSection ? "selected" : ""}>${esc(s)}</option>`).join("")}
            </select>
          </div>
          <div class="tt-filter-field">
            <label>Teacher</label>
            <select id="ttFTeacher" onchange="state.ttFilterTeacher=this.value; renderTimetableGridOnly();">
              <option value="">All Teachers</option>
              ${teacherNames.map((t) => `<option value="${esc(t)}" ${t === state.ttFilterTeacher ? "selected" : ""}>${esc(t)}</option>`).join("")}
            </select>
          </div>
          <div class="tt-filter-field">
            <label>Room / Lab</label>
            <select id="ttFRoom" onchange="state.ttFilterRoom=this.value; renderTimetableGridOnly();">
              <option value="">All Rooms</option>
              ${roomIds.map((r) => `<option value="${esc(r)}" ${r === state.ttFilterRoom ? "selected" : ""}>${esc(r)}</option>`).join("")}
            </select>
          </div>
          <button class="btn btn-sm btn-ghost" onclick="resetTimetableFilters()" title="Clear all filters"><i class="fa-solid fa-rotate"></i> Reset</button>
        </div>
        <div class="page-actions">
          <button class="btn btn-sm" onclick="undoManualEdit()" ${state.undoStack.length === 0 || isLocked ? "disabled" : ""}><i class="fa-solid fa-rotate-left"></i> Undo</button>
          <button class="btn btn-sm" onclick="redoManualEdit()" ${state.redoStack.length === 0 || isLocked ? "disabled" : ""}><i class="fa-solid fa-rotate-right"></i> Redo</button>
        </div>
      </div>

      <div class="tt-legend no-print">
        <span class="tt-legend-item"><span class="tt-legend-swatch" style="background:var(--primary);"></span> Theory Lecture</span>
        <span class="tt-legend-item"><span class="tt-legend-swatch" style="background:var(--lab);"></span> Practical / Lab</span>
        <span class="tt-legend-item"><span class="tt-legend-swatch" style="background:var(--teal);"></span> Library</span>
        <span class="tt-legend-item"><span class="tt-legend-swatch" style="background:var(--warning);"></span> Break</span>
        <span id="ttFilteredCount" class="tnum" style="margin-left:auto; color:var(--text-muted);"></span>
      </div>

      <div id="ttMobileDayBar" class="mobile-day-bar no-print"></div>
      <div id="ttConflictBanner"></div>
      <div id="ttGridContainer" class="table-wrap"></div>
    </div>
  `;

  renderTimetableGridOnly();
}

function resetTimetableFilters() {
  state.ttFilterDepartment = "";
  state.ttFilterSemester = "";
  state.ttFilterSection = "";
  state.ttFilterTeacher = "";
  state.ttFilterRoom = "";
  state.ttMobileDay = "";
  ["ttFDept", "ttFSem", "ttFSec", "ttFTeacher", "ttFRoom"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.value = "";
  });
  renderTimetableGridOnly();
}

function renderTimetableGridOnly() {
  const ttData = state.currentTimetable;
  if (!ttData) return;
  const v = ttData.version;
  const isLocked = v.status === "PUBLISHED" || v.status === "ARCHIVED";
  const entries = ttData.entries || [];
  const timeslots = ttData.timeslots || [];
  const days = ttData.working_days || ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];

  // Combined multi-criteria filtering
  const filtered = entries.filter((e) => {
    if (state.ttFilterDepartment && e.department_name !== state.ttFilterDepartment) return false;
    if (state.ttFilterSemester && e.semester_name !== state.ttFilterSemester) return false;
    if (state.ttFilterSection && e.section_name !== state.ttFilterSection) return false;
    if (state.ttFilterTeacher && e.teacher_name !== state.ttFilterTeacher) return false;
    if (state.ttFilterRoom && e.room_id !== state.ttFilterRoom) return false;
    return true;
  });

  const countEl = document.getElementById("ttFilteredCount");
  if (countEl) countEl.textContent = `Showing ${filtered.length} of ${entries.length} sessions`;

  // Mobile day switcher
  const mobileBar = document.getElementById("ttMobileDayBar");
  if (mobileBar) {
    mobileBar.innerHTML = `
      <button class="btn btn-xs ${!state.ttMobileDay ? "btn-primary" : ""}" onclick="state.ttMobileDay=''; renderTimetableGridOnly();">All Days</button>
      ${days.map((d) => `<button class="btn btn-xs ${state.ttMobileDay === d ? "btn-primary" : ""}" onclick="state.ttMobileDay='${esc(d)}'; renderTimetableGridOnly();">${esc(d.slice(0, 3))}</button>`).join("")}`;
  }

  const visibleDays = state.ttMobileDay && days.includes(state.ttMobileDay) ? [state.ttMobileDay] : days;

  // Conflict banner
  const cBanner = document.getElementById("ttConflictBanner");
  if (ttData.conflicts?.length) {
    cBanner.innerHTML = `<div class="alert-item error" style="margin-bottom:12px;"><strong>${ttData.conflicts.length} Conflict(s) Detected:</strong> ${ttData.conflicts.slice(0, 3).map((c) => esc(c.description)).join(" | ")}</div>`;
  } else {
    cBanner.innerHTML = "";
  }

  // Build lookup by day + slot_time
  const cellMap = {};
  for (const e of filtered) {
    const k = `${e.day.toLowerCase()}||${e.slot_time.trim().toLowerCase()}`;
    (cellMap[k] = cellMap[k] || []).push(e);
  }

  // Grid: Days as Columns, Time Periods as Rows
  const showSectionMeta = !state.ttFilterSection;
  let periodCounter = 0;

  const bodyRows = timeslots.map((ts) => {
    const isBrk = (ts.type || "").toLowerCase() === "break";
    if (isBrk) {
      return `<tr class="break-row"><td colspan="${visibleDays.length + 1}"><i class="fa-solid fa-mug-hot"></i> BREAK &middot; ${esc(ts.time)}</td></tr>`;
    }
    periodCounter += 1;
    const cells = visibleDays.map((day) => {
      const items = cellMap[`${day.toLowerCase()}||${ts.time.trim().toLowerCase()}`] || [];
      const cards = items.map((e) => {
        const isLab = Boolean(e.is_practical) || (e.room_type || "").toLowerCase().includes("lab");
        const cls = isLab ? "lab" : ((e.session_type || "").toLowerCase() === "library" ? "library" : "");
        return `
          <div class="tt-card ${cls}"
               draggable="${!isLocked}"
               ondragstart="onCardDragStart(event, ${e.id})"
               onclick="openEditEntryModal(${e.id})">
            <div class="tt-card-head">
              <div class="tt-card-sub">${esc(e.subject_name)}</div>
              ${isLab ? `<span class="badge badge-lab">LAB</span>` : ""}
            </div>
            <div class="tt-card-meta"><i class="fa-solid fa-user-tie"></i> ${esc(e.teacher_name)}</div>
            <div class="tt-card-meta"><i class="fa-solid fa-door-open"></i> ${esc(e.room_id)}${showSectionMeta ? ` &middot; ${esc(e.section_name)}` : ""}</div>
          </div>`;
      }).join("");
      return `
        <td ondragover="event.preventDefault(); this.classList.add('drop-target-over')"
            ondragleave="this.classList.remove('drop-target-over')"
            ondrop="onCellDrop(event, '${esc(day)}', '${esc(ts.time)}'); this.classList.remove('drop-target-over')">
          ${cards || `<div class="tt-free">—</div>`}
        </td>`;
    }).join("");

    return `
      <tr>
        <td class="period-cell">
          <div class="period-num">Period ${periodCounter}</div>
          <div class="period-time">${esc(ts.time)}</div>
        </td>
        ${cells}
      </tr>`;
  }).join("");

  document.getElementById("ttGridContainer").innerHTML = `
    <table class="tt-table">
      <thead>
        <tr>
          <th>Time / Period</th>
          ${visibleDays.map((d) => `<th>${esc(d)}</th>`).join("")}
        </tr>
      </thead>
      <tbody>${bodyRows}</tbody>
    </table>`;
}

let draggedEntryId = null;
function onCardDragStart(ev, entryId) {
  draggedEntryId = entryId;
  ev.dataTransfer.setData("text/plain", String(entryId));
}

async function onCellDrop(ev, targetDay, targetSlotTime) {
  ev.preventDefault();
  const entryId = draggedEntryId || Number(ev.dataTransfer.getData("text/plain"));
  if (!entryId) return;
  await applyEntryUpdate(entryId, { day: targetDay, slot_time: targetSlotTime });
}

function openEditEntryModal(entryId) {
  const tt = state.currentTimetable;
  if (!tt) return;
  if (tt.version.status === "PUBLISHED" || tt.version.status === "ARCHIVED") {
    showToast("Published/Archived timetables are read-only.", "warning");
    return;
  }
  const entry = tt.entries.find((e) => e.id === entryId);
  if (!entry) return;
  const days = tt.working_days || ALL_DAYS.slice(0, 6);
  const teachingSlots = (tt.timeslots || []).filter((t) => (t.type || "").toLowerCase() !== "break");

  openModal(`Edit Class: ${entry.subject_name}`, `
    <form onsubmit="submitEditEntry(event, ${entry.id})">
      <div class="form-grid">
        <div class="form-group">
          <label>Day</label>
          <select id="editEntryDay">${days.map((d) => `<option value="${esc(d)}" ${d === entry.day ? "selected" : ""}>${esc(d)}</option>`).join("")}</select>
        </div>
        <div class="form-group">
          <label>Time Slot</label>
          <select id="editEntrySlot">${teachingSlots.map((t) => `<option value="${esc(t.time)}" ${t.time === entry.slot_time ? "selected" : ""}>${esc(t.time)}</option>`).join("")}</select>
        </div>
        <div class="form-group">
          <label>Teacher</label>
          <select id="editEntryTeacher">${state.cache.teachers.map((t) => `<option value="${esc(t.name)}" ${t.name === entry.teacher_name ? "selected" : ""}>${esc(t.name)}</option>`).join("")}</select>
        </div>
        <div class="form-group">
          <label>Room / Laboratory</label>
          <select id="editEntryRoom">${state.cache.rooms.map((r) => `<option value="${esc(r.id)}" ${r.id === entry.room_id ? "selected" : ""}>${esc(r.id)} (${esc(r.room_type)}, cap ${r.capacity})</option>`).join("")}</select>
        </div>
      </div>
      <div id="editEntryError" class="auth-error hidden"></div>
      <div class="modal-foot">
        <button type="button" class="btn" onclick="closeModal()">Cancel</button>
        <button type="submit" class="btn btn-primary">Validate &amp; Save</button>
      </div>
    </form>
  `);
}

async function submitEditEntry(e, entryId) {
  e.preventDefault();
  const payload = {
    day: document.getElementById("editEntryDay").value,
    slot_time: document.getElementById("editEntrySlot").value,
    teacher_name: document.getElementById("editEntryTeacher").value,
    room_id: document.getElementById("editEntryRoom").value,
  };
  const ok = await applyEntryUpdate(entryId, payload, "editEntryError");
  if (ok) closeModal();
}

async function applyEntryUpdate(entryId, payload, errorElId = null, recordUndo = true) {
  try {
    const res = await api(`/api/v2/timetables/${state.selectedVersionId}/entries/${entryId}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    });
    if (recordUndo && res.previous) {
      state.undoStack.push({
        entryId,
        prev: { day: res.previous.day, slot_time: res.previous.slot_time, teacher_name: res.previous.teacher_name, room_id: res.previous.room_id },
        next: payload,
      });
      state.redoStack = [];
    }
    showToast("Class updated and verified with 0 conflicts.", "success");
    await renderTimetableView();
    return true;
  } catch (err) {
    const conflicts = err.detail?.conflicts || [];
    const msg = conflicts.length ? conflicts.map((c) => `${c.description} (${c.suggestion})`).join(" | ") : err.message;
    if (errorElId && document.getElementById(errorElId)) {
      const el = document.getElementById(errorElId);
      el.textContent = msg;
      el.classList.remove("hidden");
    } else {
      showToast(msg, "error");
    }
    return false;
  }
}

async function undoManualEdit() {
  const item = state.undoStack.pop();
  if (!item) return;
  const ok = await applyEntryUpdate(item.entryId, item.prev, null, false);
  if (ok) state.redoStack.push(item);
}

async function redoManualEdit() {
  const item = state.redoStack.pop();
  if (!item) return;
  const ok = await applyEntryUpdate(item.entryId, item.next, null, false);
  if (ok) state.undoStack.push(item);
}

async function validateCurrentVersion() {
  const res = await api(`/api/v2/timetables/${state.selectedVersionId}/validate`, { method: "POST" });
  showToast(res.valid ? "Validation passed with 0 conflicts!" : `Found ${res.conflict_count} conflict(s).`, res.valid ? "success" : "error");
  await renderTimetableView();
}

async function approveCurrentVersion() {
  try {
    await api(`/api/v2/timetables/${state.selectedVersionId}/approve`, { method: "POST" });
    showToast("Timetable approved and ready to publish.", "success");
    await renderTimetableView();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function publishCurrentVersion() {
  if (!confirm("Publish this timetable? Any previously published timetable will be archived.")) return;
  try {
    await api(`/api/v2/timetables/${state.selectedVersionId}/publish`, { method: "POST" });
    showToast("Timetable published successfully!", "success");
    await renderTimetableView();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function archiveCurrentVersion() {
  await api(`/api/v2/timetables/${state.selectedVersionId}/archive`, { method: "POST" });
  showToast("Timetable archived.", "info");
  await renderTimetableView();
}

async function downloadExport(kind, mode = "section") {
  if (!state.selectedVersionId) return;
  try {
    const url = kind === "pdf"
      ? `/api/v2/timetables/${state.selectedVersionId}/export/pdf?mode=${mode}`
      : `/api/v2/timetables/${state.selectedVersionId}/export/excel`;
    const resp = await api(url, { rawResponse: true });
    const blob = await resp.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = kind === "pdf" ? `timetable_v${state.selectedVersionId}_${mode}.pdf` : `timetable_v${state.selectedVersionId}.xlsx`;
    a.click();
    showToast(`Exported ${kind.toUpperCase()} successfully.`, "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

// ==========================================================================
// 3. 8-STEP EASY TIMETABLE GENERATION WIZARD
// ==========================================================================
const WIZARD_STEPS = [
  "1. Academic Info",
  "2. Classes",
  "3. Schedule",
  "4. Resources",
  "5. Availability",
  "6. Preferences",
  "7. Review",
  "8. Generate",
];

async function renderWizard() {
  const [depts, progs, sems, secs, teachers, subjects, rooms, cfg, savedDraft] = await Promise.all([
    api("/api/v2/departments"),
    api("/api/v2/programs"),
    api("/api/v2/semesters"),
    api("/api/v2/sections"),
    api("/api/v2/teachers"),
    api("/api/v2/subjects"),
    api("/api/v2/rooms"),
    api("/api/v2/config"),
    api("/api/v2/wizard/draft"),
  ]);
  Object.assign(state.cache, { departments: depts, programs: progs, semesters: sems, sections: secs, teachers, subjects, rooms, config: cfg });

  if (!state.wizardDraft) {
    if (savedDraft.exists && savedDraft.draft && Object.keys(savedDraft.draft).length) {
      state.wizardStep = savedDraft.step || 1;
      state.wizardDraft = savedDraft.draft;
    } else {
      state.wizardDraft = {
        version_name: "",
        academic_year: cfg.academic_year || "2026-2027",
        department_id: "",
        program_id: "",
        semester_id: "",
        selected_sections: secs.map((s) => s.name),
        working_days: cfg.working_days || ALL_DAYS.slice(0, 6),
        opening_time: cfg.opening_time || "09:00",
        closing_time: cfg.closing_time || "17:00",
        period_duration_minutes: cfg.period_duration_minutes || 60,
        lunch_start: cfg.lunch_break?.start_time || "12:00",
        lunch_end: cfg.lunch_break?.end_time || "13:00",
        selected_teachers: teachers.map((t) => t.name),
        selected_subjects: subjects.map((s) => s.code),
        selected_rooms: rooms.map((r) => r.id),
        prefs: {
          minimize_student_gaps: true,
          balance_teacher_workload: true,
          distribute_subjects_across_week: true,
          respect_preferred_teacher_slots: true,
        },
      };
    }
  }
  renderWizardStepUI();
}

function renderWizardStepUI() {
  const d = state.wizardDraft;
  const c = state.cache;
  const step = state.wizardStep;

  let bodyHtml = "";
  if (step === 1) {
    bodyHtml = `
      <h3 class="card-title" style="margin-bottom:14px;">Step 1: Academic Information</h3>
      <div class="form-grid">
        <div class="form-group">
          <label>Timetable Name (Optional)</label>
          <input value="${esc(d.version_name || "")}" placeholder="e.g. Fall 2026 Master Schedule" oninput="state.wizardDraft.version_name=this.value" />
        </div>
        <div class="form-group">
          <label>Academic Year</label>
          <input value="${esc(d.academic_year)}" oninput="state.wizardDraft.academic_year=this.value" />
        </div>
        <div class="form-group">
          <label>Department (All or Specific)</label>
          <select onchange="state.wizardDraft.department_id=this.value">
            <option value="">All Departments</option>
            ${c.departments.map((dp) => `<option value="${dp.id}" ${String(d.department_id) === String(dp.id) ? "selected" : ""}>${esc(dp.name)}</option>`).join("")}
          </select>
        </div>
        <div class="form-group">
          <label>Program</label>
          <select onchange="state.wizardDraft.program_id=this.value">
            <option value="">All Programs</option>
            ${c.programs.map((p) => `<option value="${p.id}" ${String(d.program_id) === String(p.id) ? "selected" : ""}>${esc(p.name)}</option>`).join("")}
          </select>
        </div>
      </div>`;
  } else if (step === 2) {
    bodyHtml = `
      <h3 class="card-title" style="margin-bottom:14px;">Step 2: Select Semester &amp; Classes</h3>
      <div class="form-group" style="max-width:320px; margin-bottom:16px;">
        <label>Semester</label>
        <select onchange="state.wizardDraft.semester_id=this.value">
          <option value="">All Semesters</option>
          ${c.semesters.map((s) => `<option value="${s.id}" ${String(d.semester_id) === String(s.id) ? "selected" : ""}>${esc(s.name)} (${esc(s.program_name)})</option>`).join("")}
        </select>
      </div>
      <label style="font-size:12.5px; font-weight:600; display:block; margin-bottom:8px;">Class Sections to Schedule (${d.selected_sections.length} selected)</label>
      <div class="chip-group">
        ${c.sections.map((s) => `
          <label class="day-chip">
            <input type="checkbox" ${d.selected_sections.includes(s.name) ? "checked" : ""} onchange="toggleWizardArr('selected_sections', '${esc(s.name)}', this.checked)" />
            <strong>${esc(s.name)}</strong> (${esc(s.branch)}, ${s.strength} students)
          </label>`).join("")}
      </div>`;
  } else if (step === 3) {
    bodyHtml = `
      <h3 class="card-title" style="margin-bottom:14px;">Step 3: College Schedule</h3>
      <div class="form-group full" style="margin-bottom:14px;">
        <label>Working Days</label>
        <div class="chip-group">
          ${ALL_DAYS.map((day) => `
            <label class="day-chip">
              <input type="checkbox" ${d.working_days.includes(day) ? "checked" : ""} onchange="toggleWizardArr('working_days', '${day}', this.checked)" />
              ${day}
            </label>`).join("")}
        </div>
      </div>
      <div class="form-grid">
        <div class="form-group"><label>Opening Time</label><input type="time" value="${esc(d.opening_time)}" onchange="state.wizardDraft.opening_time=this.value" /></div>
        <div class="form-group"><label>Closing Time</label><input type="time" value="${esc(d.closing_time)}" onchange="state.wizardDraft.closing_time=this.value" /></div>
        <div class="form-group"><label>Period Duration (minutes)</label><input type="number" min="20" max="180" value="${d.period_duration_minutes}" onchange="state.wizardDraft.period_duration_minutes=Number(this.value)" /></div>
        <div class="form-group"><label>Lunch Break</label><div style="display:flex; gap:8px;"><input type="time" value="${esc(d.lunch_start)}" onchange="state.wizardDraft.lunch_start=this.value" /><input type="time" value="${esc(d.lunch_end)}" onchange="state.wizardDraft.lunch_end=this.value" /></div></div>
      </div>`;
  } else if (step === 4) {
    bodyHtml = `
      <h3 class="card-title" style="margin-bottom:14px;">Step 4: Select Resources</h3>
      <div class="grid-3">
        <div>
          <label style="font-weight:600; font-size:12.5px;">Teachers (${d.selected_teachers.length}/${c.teachers.length})</label>
          <div style="max-height:240px; overflow-y:auto; margin-top:8px; border:1px solid var(--border); border-radius:8px; padding:8px;">
            ${c.teachers.map((t) => `<label style="display:block; padding:4px 0; font-size:12.5px;"><input type="checkbox" ${d.selected_teachers.includes(t.name) ? "checked" : ""} onchange="toggleWizardArr('selected_teachers', '${esc(t.name)}', this.checked)" /> ${esc(t.name)}</label>`).join("")}
          </div>
        </div>
        <div>
          <label style="font-weight:600; font-size:12.5px;">Subjects (${d.selected_subjects.length}/${c.subjects.length})</label>
          <div style="max-height:240px; overflow-y:auto; margin-top:8px; border:1px solid var(--border); border-radius:8px; padding:8px;">
            ${c.subjects.map((s) => `<label style="display:block; padding:4px 0; font-size:12.5px;"><input type="checkbox" ${d.selected_subjects.includes(s.code) ? "checked" : ""} onchange="toggleWizardArr('selected_subjects', '${esc(s.code)}', this.checked)" /> ${esc(s.code)} — ${esc(s.name)} (${esc(s.section)})</label>`).join("")}
          </div>
        </div>
        <div>
          <label style="font-weight:600; font-size:12.5px;">Rooms &amp; Labs (${d.selected_rooms.length}/${c.rooms.length})</label>
          <div style="max-height:240px; overflow-y:auto; margin-top:8px; border:1px solid var(--border); border-radius:8px; padding:8px;">
            ${c.rooms.map((r) => `<label style="display:block; padding:4px 0; font-size:12.5px;"><input type="checkbox" ${d.selected_rooms.includes(r.id) ? "checked" : ""} onchange="toggleWizardArr('selected_rooms', '${esc(r.id)}', this.checked)" /> ${esc(r.id)} (${esc(r.room_type)})</label>`).join("")}
          </div>
        </div>
      </div>`;
  } else if (step === 5) {
    bodyHtml = `
      <h3 class="card-title" style="margin-bottom:10px;">Step 5: Availability Check</h3>
      <p style="color:var(--text-secondary); font-size:13px;">All teacher, room, and section availability rules configured in the Availability module are automatically enforced by the solver.</p>
      <div style="display:flex; gap:10px; margin-top:12px;">
        <button class="btn" onclick="navigate('availability')"><i class="fa-solid fa-calendar-xmark"></i> Manage Granular Availability Rules</button>
      </div>`;
  } else if (step === 6) {
    bodyHtml = `
      <h3 class="card-title" style="margin-bottom:14px;">Step 6: Scheduling Preferences (Optional)</h3>
      <div class="grid-2">
        <label class="day-chip" style="padding:12px;"><input type="checkbox" ${d.prefs.minimize_student_gaps ? "checked" : ""} onchange="state.wizardDraft.prefs.minimize_student_gaps=this.checked" /> <div><strong>Minimize Student Gaps</strong><div class="form-hint">Avoid free periods between lectures</div></div></label>
        <label class="day-chip" style="padding:12px;"><input type="checkbox" ${d.prefs.balance_teacher_workload ? "checked" : ""} onchange="state.wizardDraft.prefs.balance_teacher_workload=this.checked" /> <div><strong>Balance Teacher Workload</strong><div class="form-hint">Spread faculty classes evenly across days</div></div></label>
        <label class="day-chip" style="padding:12px;"><input type="checkbox" ${d.prefs.distribute_subjects_across_week ? "checked" : ""} onchange="state.wizardDraft.prefs.distribute_subjects_across_week=this.checked" /> <div><strong>Distribute Subjects Across Days</strong><div class="form-hint">Avoid repeating the same subject on one day</div></div></label>
        <label class="day-chip" style="padding:12px;"><input type="checkbox" ${d.prefs.respect_preferred_teacher_slots ? "checked" : ""} onchange="state.wizardDraft.prefs.respect_preferred_teacher_slots=this.checked" /> <div><strong>Respect Preferred Slots</strong><div class="form-hint">Honor teacher and morning subject preferences</div></div></label>
      </div>`;
  } else if (step === 7) {
    bodyHtml = `
      <h3 class="card-title" style="margin-bottom:14px;">Step 7: Review Configuration Summary</h3>
      <div class="grid-2" style="margin-bottom:16px;">
        <div class="card" style="box-shadow:none;">
          <div><strong>Academic Year:</strong> ${esc(d.academic_year)}</div>
          <div><strong>Sections:</strong> ${d.selected_sections.length} selected</div>
          <div><strong>Teachers:</strong> ${d.selected_teachers.length} selected</div>
          <div><strong>Subjects:</strong> ${d.selected_subjects.length} selected</div>
          <div><strong>Rooms &amp; Labs:</strong> ${d.selected_rooms.length} selected</div>
        </div>
        <div class="card" style="box-shadow:none;">
          <div><strong>Working Days:</strong> ${esc(d.working_days.join(", "))}</div>
          <div><strong>Timings:</strong> ${esc(d.opening_time)} to ${esc(d.closing_time)} (${d.period_duration_minutes} min/period)</div>
          <div><strong>Lunch Break:</strong> ${esc(d.lunch_start)} - ${esc(d.lunch_end)}</div>
        </div>
      </div>
      <div id="preGenReportBox"><button class="btn" onclick="runWizardPreValidation()"><i class="fa-solid fa-stethoscope"></i> Run Pre-Generation Feasibility Check</button></div>`;
  } else {
    bodyHtml = `
      <div class="generate-cta-box">
        <i class="fa-solid fa-wand-magic-sparkles" style="font-size:32px; color:var(--primary); margin-bottom:10px;"></i>
        <h3 style="margin:0 0 8px;">Ready to Build Your Conflict-Free Timetable</h3>
        <p style="color:var(--text-secondary); margin:0 0 20px;">OR-Tools CP-SAT will guarantee zero teacher, room, and section overlaps while optimizing your preferences. Existing published timetables will not be modified.</p>
        <button id="wizardGenerateBtn" class="btn btn-primary btn-lg" onclick="launchWizardGeneration()">
          <i class="fa-solid fa-bolt"></i> GENERATE MY TIMETABLE
        </button>
        <div id="wizardJobProgress" class="hidden" style="max-width:480px; margin:20px auto 0; text-align:left;">
          <div style="display:flex; justify-content:space-between; font-size:12.5px; margin-bottom:6px;">
            <span id="wizardJobMsg">Starting solver...</span>
            <strong id="wizardJobPct">5%</strong>
          </div>
          <div class="progress-track"><div id="wizardJobBar" class="progress-fill" style="width:5%"></div></div>
        </div>
        <div id="wizardJobResult" style="margin-top:18px;"></div>
      </div>`;
  }

  document.getElementById("mainContent").innerHTML = `
    <div class="page-header">
      <div>
        <h2>Generate Timetable Wizard</h2>
        <p>Simple 8-step guided workflow to configure and generate an optimal schedule</p>
      </div>
      <div class="page-actions">
        <button class="btn btn-sm" onclick="saveWizardDraft()"><i class="fa-solid fa-floppy-disk"></i> Save Draft</button>
      </div>
    </div>

    <div class="wizard-stepper">
      ${WIZARD_STEPS.map((lbl, idx) => {
        const n = idx + 1;
        const cls = n === step ? "active" : (n < step ? "done" : "");
        return `<div class="wizard-step-pill ${cls}" onclick="state.wizardStep=${n}; renderWizardStepUI();">${lbl}</div>`;
      }).join("")}
    </div>

    <div class="card">
      ${bodyHtml}
      <div class="wizard-footer">
        <button class="btn" onclick="state.wizardStep=Math.max(1, state.wizardStep-1); renderWizardStepUI();" ${step === 1 ? "disabled" : ""}><i class="fa-solid fa-arrow-left"></i> Previous</button>
        ${step < 8 ? `<button class="btn btn-primary" onclick="state.wizardStep=Math.min(8, state.wizardStep+1); renderWizardStepUI();">Next <i class="fa-solid fa-arrow-right"></i></button>` : `<span></span>`}
      </div>
    </div>
  `;
}

function toggleWizardArr(key, val, checked) {
  const arr = state.wizardDraft[key];
  if (checked && !arr.includes(val)) arr.push(val);
  else if (!checked) state.wizardDraft[key] = arr.filter((x) => x !== val);
}

async function saveWizardDraft() {
  await api("/api/v2/wizard/draft", {
    method: "POST",
    body: JSON.stringify({ step: state.wizardStep, draft: state.wizardDraft }),
  });
  showToast("Wizard progress saved. You can resume anytime.", "success");
}

function buildWizardGeneratePayload() {
  const d = state.wizardDraft;
  return {
    version_name: d.version_name || "",
    selected_sections: d.selected_sections,
    selected_teachers: d.selected_teachers,
    selected_subjects: d.selected_subjects,
    selected_rooms: d.selected_rooms,
    config_override: {
      working_days: d.working_days,
      opening_time: d.opening_time,
      closing_time: d.closing_time,
      period_duration_minutes: d.period_duration_minutes,
      soft_constraints: {
        minimize_student_gaps: { enabled: d.prefs.minimize_student_gaps, weight: 4 },
        balance_teacher_workload: { enabled: d.prefs.balance_teacher_workload, weight: 3 },
        distribute_subjects_across_week: { enabled: d.prefs.distribute_subjects_across_week, weight: 4 },
        respect_preferred_teacher_slots: { enabled: d.prefs.respect_preferred_teacher_slots, weight: 3 },
      },
    },
  };
}

async function runWizardPreValidation() {
  const box = document.getElementById("preGenReportBox");
  box.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> Checking feasibility...`;
  const res = await api("/api/v2/validate/pre-generation", {
    method: "POST",
    body: JSON.stringify(buildWizardGeneratePayload()),
  });
  if (res.valid) {
    box.innerHTML = `<div class="alert-item" style="background:var(--success-bg); border-color:var(--success-border); color:var(--success);"><strong>Pre-Generation Check Passed!</strong> All ${res.summary.subjects} subjects across ${res.summary.sections} sections are feasible.</div>`;
  } else {
    box.innerHTML = res.errors.map((e) => `<div class="alert-item error"><strong>${esc(e.conflict_type)}:</strong> ${esc(e.description)}<div style="color:var(--text-secondary);">${esc(e.suggestion)}</div></div>`).join("");
  }
}

async function launchWizardGeneration() {
  const btn = document.getElementById("wizardGenerateBtn");
  const prog = document.getElementById("wizardJobProgress");
  const resBox = document.getElementById("wizardJobResult");
  btn.disabled = true;
  prog.classList.remove("hidden");
  resBox.innerHTML = "";

  try {
    const job = await api("/api/v2/generate", {
      method: "POST",
      body: JSON.stringify(buildWizardGeneratePayload()),
    });
    state.activeJobId = job.id;
    if (job.status === "COMPLETED" || job.status === "FAILED") {
      await handleGenerationJobState(job);
    } else {
      pollGenerationJob(job.id);
    }
  } catch (err) {
    btn.disabled = false;
    resBox.innerHTML = `<div class="alert-item error">${esc(err.message)}</div>`;
  }
}

async function pollGenerationJob(jobId) {
  const job = await api(`/api/v2/jobs/${jobId}`);
  await handleGenerationJobState(job);
}

async function handleGenerationJobState(job) {
  const msgEl = document.getElementById("wizardJobMsg");
  const pctEl = document.getElementById("wizardJobPct");
  const barEl = document.getElementById("wizardJobBar");
  const resBox = document.getElementById("wizardJobResult");
  const btn = document.getElementById("wizardGenerateBtn");

  if (msgEl) msgEl.textContent = job.message || job.status;
  if (pctEl) pctEl.textContent = `${job.progress}%`;
  if (barEl) barEl.style.width = `${job.progress}%`;

  if (job.status === "PENDING" || job.status === "RUNNING") {
    setTimeout(() => pollGenerationJob(job.id), 700);
    return;
  }

  if (btn) btn.disabled = false;
  if (job.status === "COMPLETED") {
    await api("/api/v2/wizard/draft", { method: "DELETE" });
    state.selectedVersionId = job.version_id;
    if (resBox) {
      resBox.innerHTML = `
        <div class="alert-item" style="background:var(--success-bg); border-color:var(--success-border); color:var(--success); text-align:left;">
          <strong>Success!</strong> ${esc(job.message)}
        </div>
        <button class="btn btn-success btn-lg" onclick="navigate('timetable')"><i class="fa-solid fa-table-cells"></i> Inspect Generated Timetable</button>`;
    }
    showToast("Timetable generated successfully!", "success");
  } else {
    if (resBox) {
      resBox.innerHTML = `<div class="alert-item error" style="text-align:left;"><strong>Generation Failed (${esc(job.solver_status || "ERROR")}):</strong> ${esc(job.message)}</div>`;
    }
  }
}

// ==========================================================================
// 4. TEACHERS MODULE
// ==========================================================================
async function renderTeachers() {
  const rows = await api(`/api/v2/teachers?q=${encodeURIComponent(state.searchQuery)}`);
  state.cache.teachers = rows;
  document.getElementById("mainContent").innerHTML = `
    <div class="page-header">
      <div><h2>Teachers</h2><p>Manage faculty profiles, workload limits, and weekly availability (${rows.length})</p></div>
      <div class="page-actions"><button class="btn btn-primary" onclick="openTeacherModal()"><i class="fa-solid fa-plus"></i> Add Teacher</button></div>
    </div>
    <div class="card"><div class="table-wrap">
      <table class="data-table">
        <thead><tr><th>Name</th><th>Primary Subject</th><th>Department</th><th>Weekly Load</th><th>Daily / Consec Limit</th><th>Available Days</th><th>Actions</th></tr></thead>
        <tbody>
          ${rows.map((t) => `
            <tr>
              <td><strong>${esc(t.name)}</strong>${t.email ? `<div class="form-hint">${esc(t.email)}</div>` : ""}</td>
              <td>${esc(t.subject)}</td>
              <td>${esc(t.department || "-")}</td>
              <td><span class="badge ${t.assigned_weekly_classes > t.workload ? "badge-error" : "badge-primary"}">${t.assigned_weekly_classes} / ${t.workload}</span></td>
              <td>${t.max_daily_workload || 5}/day &middot; ${t.max_consecutive || 3} consec</td>
              <td style="max-width:220px; font-size:12px;">${esc(t.availability)}</td>
              <td>
                <button class="btn btn-sm" onclick='openTeacherModal(${JSON.stringify(t).replace(/'/g, "&#39;")})'><i class="fa-solid fa-pen"></i></button>
                <button class="btn btn-sm btn-danger" onclick="deleteEntity('/api/v2/teachers/${encodeURIComponent(t.name)}', 'teachers')"><i class="fa-solid fa-trash"></i></button>
              </td>
            </tr>`).join("")}
        </tbody>
      </table>
    </div></div>`;
}

function openTeacherModal(t = null) {
  const isEdit = Boolean(t);
  openModal(isEdit ? `Edit Teacher: ${t.name}` : "Add Teacher", `
    <form onsubmit="saveTeacher(event, ${isEdit ? `'${esc(t.name)}'` : "null"})">
      <div class="form-grid">
        <div class="form-group"><label>Full Name *</label><input id="tName" value="${esc(t?.name || "")}" required /></div>
        <div class="form-group"><label>Primary Subject *</label><input id="tSubject" value="${esc(t?.subject || "")}" required /></div>
        <div class="form-group"><label>Department</label><input id="tDept" value="${esc(t?.department || "")}" /></div>
        <div class="form-group"><label>Email</label><input id="tEmail" type="email" value="${esc(t?.email || "")}" /></div>
        <div class="form-group"><label>Max Weekly Workload *</label><input id="tWorkload" type="number" min="1" max="60" value="${t?.workload ?? 18}" required /></div>
        <div class="form-group"><label>Max Daily Workload</label><input id="tDaily" type="number" min="1" max="12" value="${t?.max_daily_workload ?? 5}" /></div>
        <div class="form-group"><label>Max Consecutive Lectures</label><input id="tConsec" type="number" min="1" max="8" value="${t?.max_consecutive ?? 3}" /></div>
        <div class="form-group"><label>Preferred Periods (comma-sep)</label><input id="tPref" value="${esc(t?.preferred_periods || "")}" placeholder="09:00 - 10:00" /></div>
        <div class="form-group full"><label>Available Days (comma-sep) *</label><input id="tAvail" value="${esc(t?.availability || "Monday,Tuesday,Wednesday,Thursday,Friday,Saturday")}" required /></div>
      </div>
      <div class="modal-foot"><button type="button" class="btn" onclick="closeModal()">Cancel</button><button type="submit" class="btn btn-primary">Save Teacher</button></div>
    </form>`);
}

async function saveTeacher(e, oldName) {
  e.preventDefault();
  const payload = {
    name: document.getElementById("tName").value.trim(),
    subject: document.getElementById("tSubject").value.trim(),
    department: document.getElementById("tDept").value.trim(),
    email: document.getElementById("tEmail").value.trim(),
    workload: Number(document.getElementById("tWorkload").value),
    max_daily_workload: Number(document.getElementById("tDaily").value),
    max_consecutive: Number(document.getElementById("tConsec").value),
    preferred_periods: document.getElementById("tPref").value.trim(),
    availability: document.getElementById("tAvail").value.trim(),
  };
  try {
    await api(oldName ? `/api/v2/teachers/${encodeURIComponent(oldName)}` : "/api/v2/teachers", {
      method: oldName ? "PUT" : "POST",
      body: JSON.stringify(payload),
    });
    closeModal();
    showToast("Teacher saved.", "success");
    renderTeachers();
  } catch (err) { showToast(err.message, "error"); }
}

// ==========================================================================
// 5. SUBJECTS MODULE
// ==========================================================================
async function renderSubjects() {
  const [rows, teachers, sections, depts] = await Promise.all([
    api("/api/v2/subjects"),
    api("/api/v2/teachers"),
    api("/api/v2/sections"),
    api("/api/v2/departments"),
  ]);
  Object.assign(state.cache, { subjects: rows, teachers, sections, departments: depts });
  const filtered = rows.filter((s) => !state.searchQuery || s.name.toLowerCase().includes(state.searchQuery) || s.code.toLowerCase().includes(state.searchQuery) || s.teacher.toLowerCase().includes(state.searchQuery));

  document.getElementById("mainContent").innerHTML = `
    <div class="page-header">
      <div><h2>Subjects</h2><p>Manage courses, theory/practical classification, and teacher assignments (${filtered.length})</p></div>
      <div class="page-actions"><button class="btn btn-primary" onclick="openSubjectModal()"><i class="fa-solid fa-plus"></i> Add Subject</button></div>
    </div>
    <div class="card"><div class="table-wrap">
      <table class="data-table">
        <thead><tr><th>Code</th><th>Subject Name</th><th>Section</th><th>Teacher</th><th>Type</th><th>Sessions/Wk</th><th>Duration</th><th>Actions</th></tr></thead>
        <tbody>
          ${filtered.map((s) => `
            <tr>
              <td><strong>${esc(s.code)}</strong></td>
              <td>${esc(s.name)} ${s.elective_group ? `<span class="badge badge-neutral">${esc(s.elective_group)}</span>` : ""}</td>
              <td>${esc(s.section)}</td>
              <td>${esc(s.teacher)}</td>
              <td>${s.is_practical || (s.type || "").toLowerCase() === "lab" ? `<span class="badge badge-lab">Practical / Lab</span>` : `<span class="badge badge-primary">${esc(s.type || "Theory")}</span>`}</td>
              <td>${s.classes_per_week}</td>
              <td>${s.duration || 1} period(s)</td>
              <td>
                <button class="btn btn-sm" onclick='openSubjectModal(${JSON.stringify(s).replace(/'/g, "&#39;")})'><i class="fa-solid fa-pen"></i></button>
                <button class="btn btn-sm btn-danger" onclick="deleteEntity('/api/v2/subjects/${encodeURIComponent(s.code)}', 'subjects')"><i class="fa-solid fa-trash"></i></button>
              </td>
            </tr>`).join("")}
        </tbody>
      </table>
    </div></div>`;
}

function openSubjectModal(s = null) {
  const isEdit = Boolean(s);
  openModal(isEdit ? `Edit Subject: ${s.code}` : "Add Subject", `
    <form onsubmit="saveSubject(event, ${isEdit ? `'${esc(s.code)}'` : "null"})">
      <div class="form-grid">
        <div class="form-group"><label>Subject Code *</label><input id="sCode" value="${esc(s?.code || "")}" required /></div>
        <div class="form-group"><label>Subject Name *</label><input id="sName" value="${esc(s?.name || "")}" required /></div>
        <div class="form-group"><label>Assigned Teacher *</label>
          <select id="sTeacher" required>${state.cache.teachers.map((t) => `<option value="${esc(t.name)}" ${t.name === s?.teacher ? "selected" : ""}>${esc(t.name)} (cap ${t.workload})</option>`).join("")}</select>
        </div>
        <div class="form-group"><label>Assigned Section *</label>
          <select id="sSection" required>${state.cache.sections.map((sec) => `<option value="${esc(sec.name)}" ${sec.name === s?.section ? "selected" : ""}>${esc(sec.name)}</option>`).join("")}</select>
        </div>
        <div class="form-group"><label>Subject Type</label>
          <select id="sType">
            <option value="Classroom" ${(s?.type || "") === "Classroom" ? "selected" : ""}>Theory / Classroom</option>
            <option value="Lab" ${(s?.type || "").toLowerCase() === "lab" ? "selected" : ""}>Practical / Lab</option>
            <option value="Library" ${(s?.type || "").toLowerCase() === "library" ? "selected" : ""}>Library</option>
          </select>
        </div>
        <div class="form-group"><label>Department</label><input id="sDept" value="${esc(s?.department || "")}" /></div>
        <div class="form-group"><label>Weekly Required Sessions *</label><input id="sCpw" type="number" min="1" max="30" value="${s?.classes_per_week ?? 3}" required /></div>
        <div class="form-group"><label>Periods per Session</label><input id="sDur" type="number" min="1" max="4" value="${s?.duration ?? 1}" /></div>
        <div class="form-group"><label>Required Equipment (for Labs)</label><input id="sEquip" value="${esc(s?.required_equipment || "")}" /></div>
        <div class="form-group"><label>Elective Group (Optional)</label><input id="sElec" value="${esc(s?.elective_group || "")}" placeholder="e.g. ELECTIVE-A" /></div>
      </div>
      <div class="modal-foot"><button type="button" class="btn" onclick="closeModal()">Cancel</button><button type="submit" class="btn btn-primary">Save Subject</button></div>
    </form>`);
}

async function saveSubject(e, oldCode) {
  e.preventDefault();
  const type = document.getElementById("sType").value;
  const payload = {
    code: document.getElementById("sCode").value.trim(),
    name: document.getElementById("sName").value.trim(),
    teacher: document.getElementById("sTeacher").value,
    section: document.getElementById("sSection").value,
    type,
    is_practical: type.toLowerCase() === "lab",
    department: document.getElementById("sDept").value.trim(),
    classes_per_week: Number(document.getElementById("sCpw").value),
    duration: Number(document.getElementById("sDur").value),
    required_equipment: document.getElementById("sEquip").value.trim(),
    elective_group: document.getElementById("sElec").value.trim(),
  };
  try {
    await api(oldCode ? `/api/v2/subjects/${encodeURIComponent(oldCode)}` : "/api/v2/subjects", {
      method: oldCode ? "PUT" : "POST",
      body: JSON.stringify(payload),
    });
    closeModal();
    showToast("Subject saved.", "success");
    renderSubjects();
  } catch (err) { showToast(err.message, "error"); }
}

// ==========================================================================
// 6-9. ACADEMIC STRUCTURE: DEPARTMENTS, PROGRAMS, SEMESTERS, SECTIONS
// ==========================================================================
async function renderDepartments() {
  const rows = await api("/api/v2/departments");
  document.getElementById("mainContent").innerHTML = `
    <div class="page-header">
      <div><h2>Departments</h2><p>Manage academic departments (${rows.length})</p></div>
      <div class="page-actions"><button class="btn btn-primary" onclick="openDeptModal()"><i class="fa-solid fa-plus"></i> Add Department</button></div>
    </div>
    <div class="card"><div class="table-wrap"><table class="data-table">
      <thead><tr><th>Code</th><th>Department Name</th><th>Head of Department</th><th>Actions</th></tr></thead>
      <tbody>${rows.map((d) => `<tr><td><strong>${esc(d.code)}</strong></td><td>${esc(d.name)}</td><td>${esc(d.head_of_department || "-")}</td><td>
        <button class="btn btn-sm" onclick='openDeptModal(${JSON.stringify(d).replace(/'/g, "&#39;")})'><i class="fa-solid fa-pen"></i></button>
        <button class="btn btn-sm btn-danger" onclick="deleteEntity('/api/v2/departments/${d.id}', 'departments')"><i class="fa-solid fa-trash"></i></button>
      </td></tr>`).join("")}</tbody>
    </table></div></div>`;
}

function openDeptModal(d = null) {
  openModal(d ? "Edit Department" : "Add Department", `
    <form onsubmit="saveSimple(event, '${d ? `/api/v2/departments/${d.id}` : "/api/v2/departments"}', '${d ? "PUT" : "POST"}', () => ({code: elVal('dCode'), name: elVal('dName'), head_of_department: elVal('dHod')}), 'departments')">
      <div class="form-grid">
        <div class="form-group"><label>Code *</label><input id="dCode" value="${esc(d?.code || "")}" required /></div>
        <div class="form-group"><label>Name *</label><input id="dName" value="${esc(d?.name || "")}" required /></div>
        <div class="form-group full"><label>Head of Department</label><input id="dHod" value="${esc(d?.head_of_department || "")}" /></div>
      </div>
      <div class="modal-foot"><button type="button" class="btn" onclick="closeModal()">Cancel</button><button type="submit" class="btn btn-primary">Save</button></div>
    </form>`);
}

async function renderPrograms() {
  const [rows, depts] = await Promise.all([api("/api/v2/programs"), api("/api/v2/departments")]);
  state.cache.departments = depts;
  document.getElementById("mainContent").innerHTML = `
    <div class="page-header">
      <div><h2>Programs</h2><p>Degree programs offered across departments (${rows.length})</p></div>
      <div class="page-actions"><button class="btn btn-primary" onclick="openProgramModal()"><i class="fa-solid fa-plus"></i> Add Program</button></div>
    </div>
    <div class="card"><div class="table-wrap"><table class="data-table">
      <thead><tr><th>Code</th><th>Program Name</th><th>Department</th><th>Duration</th><th>Actions</th></tr></thead>
      <tbody>${rows.map((p) => `<tr><td><strong>${esc(p.code)}</strong></td><td>${esc(p.name)}</td><td>${esc(p.department_name || "-")}</td><td>${p.duration_years} years</td><td>
        <button class="btn btn-sm" onclick='openProgramModal(${JSON.stringify(p).replace(/'/g, "&#39;")})'><i class="fa-solid fa-pen"></i></button>
        <button class="btn btn-sm btn-danger" onclick="deleteEntity('/api/v2/programs/${p.id}', 'programs')"><i class="fa-solid fa-trash"></i></button>
      </td></tr>`).join("")}</tbody>
    </table></div></div>`;
}

function openProgramModal(p = null) {
  openModal(p ? "Edit Program" : "Add Program", `
    <form onsubmit="saveSimple(event, '${p ? `/api/v2/programs/${p.id}` : "/api/v2/programs"}', '${p ? "PUT" : "POST"}', () => ({code: elVal('pCode'), name: elVal('pName'), department_id: elVal('pDept') ? Number(elVal('pDept')) : null, duration_years: Number(elVal('pDur'))}), 'programs')">
      <div class="form-grid">
        <div class="form-group"><label>Code *</label><input id="pCode" value="${esc(p?.code || "")}" required /></div>
        <div class="form-group"><label>Name *</label><input id="pName" value="${esc(p?.name || "")}" required /></div>
        <div class="form-group"><label>Department</label><select id="pDept"><option value="">None</option>${state.cache.departments.map((d) => `<option value="${d.id}" ${d.id === p?.department_id ? "selected" : ""}>${esc(d.name)}</option>`).join("")}</select></div>
        <div class="form-group"><label>Duration (Years)</label><input id="pDur" type="number" min="1" max="8" value="${p?.duration_years ?? 4}" /></div>
      </div>
      <div class="modal-foot"><button type="button" class="btn" onclick="closeModal()">Cancel</button><button type="submit" class="btn btn-primary">Save</button></div>
    </form>`);
}

async function renderSemesters() {
  const [rows, progs] = await Promise.all([api("/api/v2/semesters"), api("/api/v2/programs")]);
  state.cache.programs = progs;
  document.getElementById("mainContent").innerHTML = `
    <div class="page-header">
      <div><h2>Semesters</h2><p>Active academic semesters per program (${rows.length})</p></div>
      <div class="page-actions"><button class="btn btn-primary" onclick="openSemesterModal()"><i class="fa-solid fa-plus"></i> Add Semester</button></div>
    </div>
    <div class="card"><div class="table-wrap"><table class="data-table">
      <thead><tr><th>Number</th><th>Semester Name</th><th>Program</th><th>Academic Year</th><th>Actions</th></tr></thead>
      <tbody>${rows.map((s) => `<tr><td>${s.number}</td><td><strong>${esc(s.name)}</strong></td><td>${esc(s.program_name || "-")}</td><td>${esc(s.academic_year_name || "-")}</td><td>
        <button class="btn btn-sm btn-danger" onclick="deleteEntity('/api/v2/semesters/${s.id}', 'semesters')"><i class="fa-solid fa-trash"></i></button>
      </td></tr>`).join("")}</tbody>
    </table></div></div>`;
}

function openSemesterModal() {
  openModal("Add Semester", `
    <form onsubmit="saveSimple(event, '/api/v2/semesters', 'POST', () => ({number: Number(elVal('semNum')), name: elVal('semName'), program_id: elVal('semProg') ? Number(elVal('semProg')) : null}), 'semesters')">
      <div class="form-grid">
        <div class="form-group"><label>Semester Number *</label><input id="semNum" type="number" min="1" max="12" value="1" required /></div>
        <div class="form-group"><label>Name *</label><input id="semName" value="Semester 1" required /></div>
        <div class="form-group full"><label>Program</label><select id="semProg"><option value="">All</option>${state.cache.programs.map((p) => `<option value="${p.id}">${esc(p.name)}</option>`).join("")}</select></div>
      </div>
      <div class="modal-foot"><button type="button" class="btn" onclick="closeModal()">Cancel</button><button type="submit" class="btn btn-primary">Save</button></div>
    </form>`);
}

async function renderSections() {
  const [rows, depts] = await Promise.all([api("/api/v2/sections"), api("/api/v2/departments")]);
  state.cache.departments = depts;
  document.getElementById("mainContent").innerHTML = `
    <div class="page-header">
      <div><h2>Sections</h2><p>Manage student sections, strength, and daily lecture caps (${rows.length})</p></div>
      <div class="page-actions"><button class="btn btn-primary" onclick="openSectionModal()"><i class="fa-solid fa-plus"></i> Add Section</button></div>
    </div>
    <div class="card"><div class="table-wrap"><table class="data-table">
      <thead><tr><th>Section Name</th><th>Department / Branch</th><th>Year</th><th>Strength</th><th>Max Daily Lectures</th><th>Actions</th></tr></thead>
      <tbody>${rows.map((s) => `<tr><td><strong>${esc(s.name)}</strong></td><td>${esc(s.department_name || s.branch)}</td><td>${esc(s.year)}</td><td>${s.strength}</td><td>${s.max_daily_lectures || 7}</td><td>
        <button class="btn btn-sm" onclick='openSectionModal(${JSON.stringify(s).replace(/'/g, "&#39;")})'><i class="fa-solid fa-pen"></i></button>
        <button class="btn btn-sm btn-danger" onclick="deleteEntity('/api/v2/sections/${encodeURIComponent(s.name)}', 'sections')"><i class="fa-solid fa-trash"></i></button>
      </td></tr>`).join("")}</tbody>
    </table></div></div>`;
}

function openSectionModal(s = null) {
  openModal(s ? `Edit Section: ${s.name}` : "Add Section", `
    <form onsubmit="saveSimple(event, '${s ? `/api/v2/sections/${encodeURIComponent(s.name)}` : "/api/v2/sections"}', '${s ? "PUT" : "POST"}', () => ({name: elVal('secName'), branch: elVal('secBranch'), year: elVal('secYear'), section: elVal('secLetter'), strength: Number(elVal('secStr')), max_daily_lectures: Number(elVal('secMax'))}), 'sections')">
      <div class="form-grid">
        <div class="form-group"><label>Section Name *</label><input id="secName" value="${esc(s?.name || "")}" placeholder="e.g. CSE-3A" required /></div>
        <div class="form-group"><label>Department / Branch *</label><input id="secBranch" value="${esc(s?.branch || "Computer Science")}" required /></div>
        <div class="form-group"><label>Academic Year</label><input id="secYear" value="${esc(s?.year || "3rd Year")}" /></div>
        <div class="form-group"><label>Section Letter</label><input id="secLetter" value="${esc(s?.section || "A")}" /></div>
        <div class="form-group"><label>Student Strength *</label><input id="secStr" type="number" min="1" value="${s?.strength ?? 50}" required /></div>
        <div class="form-group"><label>Max Daily Lectures</label><input id="secMax" type="number" min="1" max="14" value="${s?.max_daily_lectures ?? 7}" /></div>
      </div>
      <div class="modal-foot"><button type="button" class="btn" onclick="closeModal()">Cancel</button><button type="submit" class="btn btn-primary">Save Section</button></div>
    </form>`);
}

// ==========================================================================
// 10-12. CLASSROOMS & LABS, TIME SLOTS, AVAILABILITY
// ==========================================================================
async function renderRooms() {
  const rows = await api("/api/v2/rooms");
  document.getElementById("mainContent").innerHTML = `
    <div class="page-header">
      <div><h2>Classrooms &amp; Laboratories</h2><p>Manage rooms, specialized labs, capacities, and facilities (${rows.length})</p></div>
      <div class="page-actions"><button class="btn btn-primary" onclick="openRoomModal()"><i class="fa-solid fa-plus"></i> Add Room / Lab</button></div>
    </div>
    <div class="card"><div class="table-wrap"><table class="data-table">
      <thead><tr><th>Room Number</th><th>Type</th><th>Building</th><th>Capacity</th><th>Facilities / Equipment</th><th>Actions</th></tr></thead>
      <tbody>${rows.map((r) => `<tr>
        <td><strong>${esc(r.id)}</strong></td>
        <td><span class="badge ${r.kind === "lab" ? "badge-lab" : "badge-primary"}">${esc(r.room_type)}</span></td>
        <td>${esc(r.building)}</td>
        <td>${r.capacity}</td>
        <td>${esc(r.facilities || "-")}</td>
        <td>
          <button class="btn btn-sm" onclick='openRoomModal(${JSON.stringify(r).replace(/'/g, "&#39;")})'><i class="fa-solid fa-pen"></i></button>
          <button class="btn btn-sm btn-danger" onclick="deleteEntity('/api/v2/rooms/${r.kind}/${encodeURIComponent(r.id)}', 'rooms')"><i class="fa-solid fa-trash"></i></button>
        </td>
      </tr>`).join("")}</tbody>
    </table></div></div>`;
}

function openRoomModal(r = null) {
  const types = ["Normal Classroom", "Computer Lab", "Physics Lab", "Chemistry Lab", "Seminar Hall", "Library"];
  openModal(r ? `Edit Room: ${r.id}` : "Add Classroom / Laboratory", `
    <form onsubmit="saveSimple(event, '${r ? `/api/v2/rooms/${encodeURIComponent(r.id)}` : "/api/v2/rooms"}', '${r ? "PUT" : "POST"}', () => { const rt=elVal('rType'); return {id: elVal('rId'), kind: rt.toLowerCase().includes('lab') ? 'lab' : 'room', room_type: rt, building: elVal('rBldg'), capacity: Number(elVal('rCap')), facilities: elVal('rFac'), availability: elVal('rAvail')}; }, 'rooms')">
      <div class="form-grid">
        <div class="form-group"><label>Room / Lab Number *</label><input id="rId" value="${esc(r?.id || "")}" required /></div>
        <div class="form-group"><label>Room Type</label><select id="rType">${types.map((t) => `<option value="${t}" ${t === r?.room_type ? "selected" : ""}>${t}</option>`).join("")}</select></div>
        <div class="form-group"><label>Building</label><input id="rBldg" value="${esc(r?.building || "Main Block")}" /></div>
        <div class="form-group"><label>Seating Capacity *</label><input id="rCap" type="number" min="1" value="${r?.capacity ?? 60}" required /></div>
        <div class="form-group full"><label>Facilities / Equipment</label><input id="rFac" value="${esc(r?.facilities || "")}" placeholder="Projector, 60 PCs, Linux OS" /></div>
        <div class="form-group full"><label>Available Days *</label><input id="rAvail" value="${esc(r?.availability || "Monday,Tuesday,Wednesday,Thursday,Friday,Saturday")}" required /></div>
      </div>
      <div class="modal-foot"><button type="button" class="btn" onclick="closeModal()">Cancel</button><button type="submit" class="btn btn-primary">Save</button></div>
    </form>`);
}

async function renderTimeslots() {
  const rows = await api("/api/timeslots");
  document.getElementById("mainContent").innerHTML = `
    <div class="page-header">
      <div><h2>Time Slots</h2><p>Daily teaching periods and break intervals (${rows.length})</p></div>
      <div class="page-actions">
        <button class="btn" onclick="navigate('configuration')"><i class="fa-solid fa-sliders"></i> Auto-Generate from Config</button>
        <button class="btn btn-primary" onclick="openTimeslotModal()"><i class="fa-solid fa-plus"></i> Add Time Slot</button>
      </div>
    </div>
    <div class="card"><div class="table-wrap"><table class="data-table">
      <thead><tr><th>Order</th><th>Time Interval</th><th>Type</th><th>Actions</th></tr></thead>
      <tbody>${rows.map((ts) => `<tr>
        <td>${ts.order_index}</td>
        <td><strong>${esc(ts.time)}</strong></td>
        <td><span class="badge ${ts.type.toLowerCase() === "break" ? "badge-warning" : "badge-primary"}">${esc(ts.type)}</span></td>
        <td><button class="btn btn-sm btn-danger" onclick="deleteEntity('/api/timeslots/${encodeURIComponent(ts.time)}', 'timeslots')"><i class="fa-solid fa-trash"></i></button></td>
      </tr>`).join("")}</tbody>
    </table></div></div>`;
}

function openTimeslotModal() {
  openModal("Add Time Slot", `
    <form onsubmit="saveSimple(event, '/api/timeslots', 'POST', () => ({time: elVal('tsTime'), type: elVal('tsType'), order_index: Number(elVal('tsOrder'))}), 'timeslots')">
      <div class="form-grid">
        <div class="form-group"><label>Time Interval *</label><input id="tsTime" placeholder="16:00 - 17:00" required /></div>
        <div class="form-group"><label>Type</label><select id="tsType"><option value="Teaching">Teaching</option><option value="Break">Break</option></select></div>
        <div class="form-group"><label>Order Index</label><input id="tsOrder" type="number" min="1" value="9" /></div>
      </div>
      <div class="modal-foot"><button type="button" class="btn" onclick="closeModal()">Cancel</button><button type="submit" class="btn btn-primary">Save</button></div>
    </form>`);
}

async function renderAvailability() {
  const [rules, holidays, teachers, rooms, sections, timeslots] = await Promise.all([
    api("/api/v2/availability"),
    api("/api/v2/holidays"),
    api("/api/v2/teachers"),
    api("/api/v2/rooms"),
    api("/api/v2/sections"),
    api("/api/timeslots"),
  ]);
  Object.assign(state.cache, { teachers, rooms, sections, timeslots });

  document.getElementById("mainContent").innerHTML = `
    <div class="page-header">
      <div><h2>Availability &amp; Holidays</h2><p>Define unavailable or preferred slots for teachers, rooms, and sections</p></div>
      <div class="page-actions">
        <button class="btn" onclick="openHolidayModal()"><i class="fa-solid fa-calendar-day"></i> Add Holiday</button>
        <button class="btn btn-primary" onclick="openAvailRuleModal()"><i class="fa-solid fa-plus"></i> Add Availability Rule</button>
      </div>
    </div>
    <div class="grid-2">
      <div class="card">
        <div class="card-header"><h3 class="card-title">Unavailability &amp; Preference Rules (${rules.length})</h3></div>
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>Entity</th><th>Day</th><th>Slot</th><th>Rule</th><th></th></tr></thead>
          <tbody>${rules.map((r) => `<tr>
            <td><strong>${esc(r.entity_id)}</strong> <span class="badge badge-neutral">${esc(r.entity_type)}</span></td>
            <td>${esc(r.day)}</td>
            <td>${esc(r.slot_time || "Full Day")}</td>
            <td><span class="badge ${r.rule_type === "PREFERRED" ? "badge-success" : "badge-error"}">${esc(r.rule_type)}</span></td>
            <td><button class="btn btn-sm btn-danger" onclick="deleteEntity('/api/v2/availability/${r.id}', 'availability')"><i class="fa-solid fa-trash"></i></button></td>
          </tr>`).join("") || `<tr><td colspan="5" style="color:var(--text-secondary); text-align:center;">No granular rules added yet.</td></tr>`}</tbody>
        </table></div>
      </div>
      <div class="card">
        <div class="card-header"><h3 class="card-title">Institutional Holidays (${holidays.length})</h3></div>
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>Date</th><th>Holiday Name</th><th></th></tr></thead>
          <tbody>${holidays.map((h) => `<tr><td>${esc(h.holiday_date)}</td><td><strong>${esc(h.name)}</strong></td><td><button class="btn btn-sm btn-danger" onclick="deleteEntity('/api/v2/holidays/${h.id}', 'availability')"><i class="fa-solid fa-trash"></i></button></td></tr>`).join("") || `<tr><td colspan="3" style="color:var(--text-secondary); text-align:center;">No holidays scheduled.</td></tr>`}</tbody>
        </table></div>
      </div>
    </div>`;
}

function openAvailRuleModal() {
  const entities = [
    ...state.cache.teachers.map((t) => ({ type: "teacher", id: t.name })),
    ...state.cache.rooms.map((r) => ({ type: "room", id: r.id })),
    ...state.cache.sections.map((s) => ({ type: "section", id: s.name })),
  ];
  openModal("Add Availability Rule", `
    <form onsubmit="saveSimple(event, '/api/v2/availability', 'POST', () => { const [et, eid] = elVal('arEntity').split('||'); return {entity_type: et, entity_id: eid, day: elVal('arDay'), slot_time: elVal('arSlot'), rule_type: elVal('arRule'), reason: elVal('arReason')}; }, 'availability')">
      <div class="form-grid">
        <div class="form-group full"><label>Teacher / Room / Section *</label><select id="arEntity">${entities.map((e) => `<option value="${e.type}||${esc(e.id)}">[${e.type.toUpperCase()}] ${esc(e.id)}</option>`).join("")}</select></div>
        <div class="form-group"><label>Day</label><select id="arDay">${ALL_DAYS.map((d) => `<option value="${d}">${d}</option>`).join("")}</select></div>
        <div class="form-group"><label>Time Slot (Blank = Full Day)</label><select id="arSlot"><option value="">Full Day</option>${state.cache.timeslots.map((t) => `<option value="${esc(t.time)}">${esc(t.time)}</option>`).join("")}</select></div>
        <div class="form-group"><label>Rule Type</label><select id="arRule"><option value="UNAVAILABLE">UNAVAILABLE</option><option value="PREFERRED">PREFERRED</option></select></div>
        <div class="form-group"><label>Reason</label><input id="arReason" placeholder="Optional note" /></div>
      </div>
      <div class="modal-foot"><button type="button" class="btn" onclick="closeModal()">Cancel</button><button type="submit" class="btn btn-primary">Save Rule</button></div>
    </form>`);
}

function openHolidayModal() {
  openModal("Add Holiday", `
    <form onsubmit="saveSimple(event, '/api/v2/holidays', 'POST', () => ({holiday_date: elVal('hDate'), name: elVal('hName')}), 'availability')">
      <div class="form-grid">
        <div class="form-group"><label>Date *</label><input id="hDate" type="date" required /></div>
        <div class="form-group"><label>Holiday Name *</label><input id="hName" placeholder="e.g. Independence Day" required /></div>
      </div>
      <div class="modal-foot"><button type="button" class="btn" onclick="closeModal()">Cancel</button><button type="submit" class="btn btn-primary">Add Holiday</button></div>
    </form>`);
}

// ==========================================================================
// 13. DYNAMIC INSTITUTION CONFIGURATION & VERSIONING
// ==========================================================================
async function renderConfiguration() {
  const [cfg, versions] = await Promise.all([api("/api/v2/config"), api("/api/v2/config/versions")]);
  state.cache.config = cfg;

  document.getElementById("mainContent").innerHTML = `
    <div class="page-header">
      <div><h2>Institution Configuration</h2><p>Dynamic schedule rules (Active: v${cfg.version}) — nothing is hardcoded</p></div>
    </div>
    <div class="grid-2">
      <div class="card">
        <h3 class="card-title" style="margin-bottom:14px;">Schedule &amp; Workload Rules</h3>
        <form onsubmit="saveInstitutionConfig(event)">
          <div class="form-grid">
            <div class="form-group full"><label>Configuration Name</label><input id="cfgName" value="${esc(cfg.name || "Standard Schedule")}" /></div>
            <div class="form-group full">
              <label>Working Days</label>
              <div class="chip-group">${ALL_DAYS.map((day) => `<label class="day-chip"><input type="checkbox" class="cfgDayCb" value="${day}" ${(cfg.working_days || []).includes(day) ? "checked" : ""} /> ${day}</label>`).join("")}</div>
            </div>
            <div class="form-group"><label>Opening Time</label><input id="cfgOpen" type="time" value="${esc(cfg.opening_time)}" /></div>
            <div class="form-group"><label>Closing Time</label><input id="cfgClose" type="time" value="${esc(cfg.closing_time)}" /></div>
            <div class="form-group"><label>Period Duration (min)</label><input id="cfgDur" type="number" min="20" max="180" value="${cfg.period_duration_minutes}" /></div>
            <div class="form-group"><label>Periods / Day</label><input id="cfgPpd" type="number" min="1" max="14" value="${cfg.periods_per_day}" /></div>
            <div class="form-group"><label>Lunch Break Start</label><input id="cfgLbStart" type="time" value="${esc(cfg.lunch_break?.start_time || "12:00")}" /></div>
            <div class="form-group"><label>Lunch Break End</label><input id="cfgLbEnd" type="time" value="${esc(cfg.lunch_break?.end_time || "13:00")}" /></div>
            <div class="form-group"><label>Max Teacher Daily Load</label><input id="cfgTDaily" type="number" min="1" max="12" value="${cfg.max_teacher_daily_workload}" /></div>
            <div class="form-group"><label>Max Consecutive Lectures</label><input id="cfgConsec" type="number" min="1" max="8" value="${cfg.max_consecutive_lectures}" /></div>
            <div class="form-group"><label>Solver Time Limit (sec)</label><input id="cfgTimeLim" type="number" min="1" max="120" value="${cfg.solver_time_limit_seconds}" /></div>
            <div class="form-group" style="justify-content:center;"><label class="day-chip"><input id="cfgSyncSlots" type="checkbox" /> Auto-rebuild Time Slots table from this config</label></div>
          </div>
          <div style="margin-top:16px;"><button type="submit" class="btn btn-primary"><i class="fa-solid fa-floppy-disk"></i> Save as New Config Version</button></div>
        </form>
      </div>

      <div class="card">
        <h3 class="card-title" style="margin-bottom:14px;">Configuration Version History</h3>
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>Ver</th><th>Name</th><th>Schedule</th><th>Status</th><th></th></tr></thead>
          <tbody>${versions.map((v) => `<tr>
            <td><strong>v${v.version}</strong></td>
            <td>${esc(v.name)}</td>
            <td style="font-size:12px;">${v.working_days.length}d &middot; ${v.opening_time}-${v.closing_time} (${v.period_duration_minutes}m)</td>
            <td>${v.is_active ? `<span class="badge badge-success">Active</span>` : `<span class="badge badge-neutral">Saved</span>`}</td>
            <td>${!v.is_active ? `<button class="btn btn-sm" onclick="activateConfigVersion(${v.version})">Activate</button>` : ""}</td>
          </tr>`).join("")}</tbody>
        </table></div>
      </div>
    </div>`;
}

async function saveInstitutionConfig(e) {
  e.preventDefault();
  const working_days = [...document.querySelectorAll(".cfgDayCb:checked")].map((cb) => cb.value);
  const payload = {
    name: elVal("cfgName"),
    institution_name: state.dashboard?.institution?.name || "TimeOptima College",
    working_days,
    opening_time: elVal("cfgOpen"),
    closing_time: elVal("cfgClose"),
    period_duration_minutes: Number(elVal("cfgDur")),
    periods_per_day: Number(elVal("cfgPpd")),
    lunch_break: { enabled: true, start_time: elVal("cfgLbStart"), end_time: elVal("cfgLbEnd"), label: "Lunch Break" },
    max_teacher_daily_workload: Number(elVal("cfgTDaily")),
    max_consecutive_lectures: Number(elVal("cfgConsec")),
    solver_time_limit_seconds: Number(elVal("cfgTimeLim")),
    sync_timeslots: document.getElementById("cfgSyncSlots").checked,
  };
  try {
    const res = await api("/api/v2/config", { method: "POST", body: JSON.stringify(payload) });
    showToast(`Saved Configuration v${res.version} and set as active.`, "success");
    renderConfiguration();
  } catch (err) { showToast(err.message, "error"); }
}

async function activateConfigVersion(vNum) {
  await api(`/api/v2/config/versions/${vNum}/activate`, { method: "POST" });
  showToast(`Activated Configuration v${vNum}.`, "success");
  renderConfiguration();
}

// ==========================================================================
// 14. REPORTS & 15. SETTINGS
// ==========================================================================
async function renderReports() {
  const rep = await api("/api/v2/reports/utilization");
  state.selectedVersionId = rep.version_id || state.selectedVersionId;
  const capPerRoom = rep.weekly_capacity_per_room || 0;

  document.getElementById("mainContent").innerHTML = `
    <div class="page-header">
      <div><h2>Reports &amp; Analytics</h2><p>Room utilization, teacher workload (in weekly periods), and exportable reports</p></div>
      <div class="page-actions">
        ${rep.version_id ? `
          <button class="btn" onclick="downloadExport('pdf', 'room')"><i class="fa-solid fa-file-pdf"></i> Room Utilization PDF</button>
          <button class="btn btn-primary" onclick="downloadExport('excel')"><i class="fa-solid fa-file-excel"></i> Full Excel Workbook</button>
        ` : ""}
      </div>
    </div>
    <div class="grid-2">
      <div class="card">
        <div class="card-header"><h3 class="card-title">Room Utilization</h3><span class="card-subtitle">Capacity: ${capPerRoom} periods/wk</span></div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Room / Lab</th><th>Type</th><th>Booked</th><th>Available</th><th>Utilization</th></tr></thead>
            <tbody>${(rep.rooms || []).map((r) => {
              const avail = Math.max(0, capPerRoom - r.periods);
              return `<tr>
                <td><strong>${esc(r.room_id)}</strong></td>
                <td><span class="badge ${(r.room_type || "").toLowerCase().includes("lab") ? "badge-lab" : "badge-neutral"}">${esc(r.room_type)}</span></td>
                <td class="tnum">${r.periods} periods</td>
                <td class="tnum">${avail} periods</td>
                <td class="tnum"><strong>${r.utilization_pct}%</strong></td>
              </tr>`;
            }).join("") || `<tr><td colspan="5" style="color:var(--text-secondary); text-align:center;">No room utilization data available.</td></tr>`}</tbody>
          </table>
        </div>
      </div>
      <div class="card">
        <div class="card-header"><h3 class="card-title">Teacher Workload Distribution</h3><span class="card-subtitle">Weekly periods</span></div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Teacher</th><th>Assigned</th><th>Max Allowed</th><th>Load %</th><th>Status</th></tr></thead>
            <tbody>${(rep.teachers || []).map((t) => {
              const st = t.periods > t.capacity ? "Overloaded" : (t.load_pct >= 85 ? "High Load" : (t.periods > 0 ? "Balanced" : "Unassigned"));
              return `<tr>
                <td><strong>${esc(t.teacher)}</strong></td>
                <td class="tnum">${t.periods} periods</td>
                <td class="tnum">${t.capacity} periods</td>
                <td class="tnum"><strong>${t.load_pct}%</strong></td>
                <td>${workloadStatusBadge(st)}</td>
              </tr>`;
            }).join("") || `<tr><td colspan="5" style="color:var(--text-secondary); text-align:center;">No teacher workload data available.</td></tr>`}</tbody>
          </table>
        </div>
      </div>
    </div>`;
}

async function renderSettings() {
  const [inst, years] = await Promise.all([api("/api/v2/institution"), api("/api/v2/academic-years")]);
  document.getElementById("mainContent").innerHTML = `
    <div class="page-header"><div><h2>Settings</h2><p>Institution profile, academic years, and administrator security</p></div></div>
    <div class="grid-2">
      <div class="card">
        <h3 class="card-title" style="margin-bottom:14px;">Institution Profile</h3>
        <form onsubmit="saveSimple(event, '/api/v2/institution', 'PUT', () => ({name: elVal('instName'), code: elVal('instCode'), address: elVal('instAddr')}), 'settings')">
          <div class="form-group" style="margin-bottom:12px;"><label>Institution Name</label><input id="instName" value="${esc(inst.name)}" required /></div>
          <div class="form-group" style="margin-bottom:12px;"><label>Institution Code</label><input id="instCode" value="${esc(inst.code)}" required /></div>
          <div class="form-group" style="margin-bottom:14px;"><label>Campus Address</label><input id="instAddr" value="${esc(inst.address || "")}" /></div>
          <button type="submit" class="btn btn-primary">Save Profile</button>
        </form>
      </div>
      <div class="card">
        <h3 class="card-title" style="margin-bottom:14px;">Change Administrator Password</h3>
        <form onsubmit="changeAdminPassword(event)">
          <div class="form-group" style="margin-bottom:12px;"><label>Current Password</label><input id="pwCur" type="password" required /></div>
          <div class="form-group" style="margin-bottom:14px;"><label>New Password (min 6 chars)</label><input id="pwNew" type="password" minlength="6" required /></div>
          <button type="submit" class="btn btn-primary">Update Password</button>
        </form>
      </div>
    </div>
    <div class="card" style="margin-top:16px;">
      <div class="card-header"><h3 class="card-title">Academic Years</h3><button class="btn btn-sm btn-primary" onclick="openAYModal()">Add Academic Year</button></div>
      <table class="data-table"><thead><tr><th>Name</th><th>Start</th><th>End</th><th>Status</th><th></th></tr></thead>
        <tbody>${years.map((y) => `<tr><td><strong>${esc(y.name)}</strong></td><td>${esc(y.start_date || "-")}</td><td>${esc(y.end_date || "-")}</td><td>${y.is_active ? `<span class="badge badge-success">Active</span>` : `<span class="badge badge-neutral">Inactive</span>`}</td><td><button class="btn btn-sm btn-danger" onclick="deleteEntity('/api/v2/academic-years/${y.id}', 'settings')"><i class="fa-solid fa-trash"></i></button></td></tr>`).join("")}</tbody>
      </table>
    </div>`;
}

function openAYModal() {
  openModal("Add Academic Year", `
    <form onsubmit="saveSimple(event, '/api/v2/academic-years', 'POST', () => ({name: elVal('ayName'), start_date: elVal('ayStart'), end_date: elVal('ayEnd'), is_active: true}), 'settings')">
      <div class="form-grid">
        <div class="form-group full"><label>Academic Year Name *</label><input id="ayName" placeholder="2027-2028" required /></div>
        <div class="form-group"><label>Start Date</label><input id="ayStart" type="date" /></div>
        <div class="form-group"><label>End Date</label><input id="ayEnd" type="date" /></div>
      </div>
      <div class="modal-foot"><button type="button" class="btn" onclick="closeModal()">Cancel</button><button type="submit" class="btn btn-primary">Save</button></div>
    </form>`);
}

async function changeAdminPassword(e) {
  e.preventDefault();
  try {
    await api("/api/v2/settings/change-password", {
      method: "POST",
      body: JSON.stringify({ current_password: elVal("pwCur"), new_password: elVal("pwNew") }),
    });
    showToast("Password updated successfully.", "success");
    e.target.reset();
  } catch (err) { showToast(err.message, "error"); }
}

// ==========================================================================
// Shared CRUD Helpers
// ==========================================================================
function elVal(id) { return (document.getElementById(id)?.value || "").trim(); }

async function saveSimple(e, url, method, buildPayload, refreshView) {
  e.preventDefault();
  try {
    await api(url, { method, body: JSON.stringify(buildPayload()) });
    closeModal();
    showToast("Saved successfully.", "success");
    await renderView(refreshView);
  } catch (err) { showToast(err.message, "error"); }
}

async function deleteEntity(url, refreshView) {
  if (!confirm("Are you sure you want to delete this record?")) return;
  try {
    await api(url, { method: "DELETE" });
    showToast("Deleted successfully.", "success");
    await renderView(refreshView);
  } catch (err) { showToast(err.message, "error"); }
}

document.addEventListener("DOMContentLoaded", initApp);
