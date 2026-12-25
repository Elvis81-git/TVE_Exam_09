// ============================================================
// 【系統設定】請在部署 Google Apps Script 後，將網頁應用程式網址貼於此處
// ============================================================
const GAS_URL = "https://script.google.com/macros/s/AKfycbwrK7OQasVSi7CYuMdbvFu2Dcy0ZzBxvzYoFuKRU4nyFEdzuwuIjPH-LYHA0PxE7iZ8yA/exec";

const SESSION_USER_KEY = "tve_exam_user";
const DEMO_HISTORY_KEY = "tve_demo_history";

const state = {
  user: null,          // { account, name, isDemo }
  authMode: "login",   // "login" | "register"
  exams: [],           // manifest metadata (lazy-load full exam on start)
  manifest: null,
  examCache: {},
  history: [],         // Array of { timestamp, account, name, exam_title, score, total_questions, wrong_details }
  currentExam: null,
  answers: {},         // { [questionNumber]: "A"|"B"|"C"|"D" }
  currentIndex: 0,     // 0-based index for single-question mode
  viewMode: "single",  // "single" | "all"
  timerSeconds: 0,
  timerHandle: null,
  lastRecordPayload: null,
  leaderboard: null,
  lbMode: "subject", // "subject" | "exam"
  lbCategory: "all", // "all" | 群別名稱（如 "共同科目"、"商業與管理群"）
  lbSelectedKey: "",
};

// ============================================================
// 工具函式
// ============================================================
function isGasConfigured() {
  return Boolean(GAS_URL && GAS_URL !== "在此填入部署後的網址" && GAS_URL.startsWith("http"));
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/**
 * 安全渲染題目文字：跳脫 HTML 標籤（避免試題中的 <html>/<table> 程式碼被瀏覽器解析），
 * 但保留 <sub>/<sup> 與突顯 [圖表題，請參考原卷第 X 題] 提示。
 */
function formatQuestionText(raw, preserveLines = false) {
  let safe = escapeHtml(raw);
  safe = safe.replace(/&lt;(sub|sup)&gt;(.*?)&lt;\/\1&gt;/g, "<$1>$2</$1>");
  safe = safe.replace(
    /(\[圖表題，請參考原卷第\s*\d+\s*題\])/g,
    '<span class="figure-note">$1</span>'
  );
  if (!preserveLines) {
    // PDF extraction leaves a newline at every printed line break;
    // fold single newlines mid-sentence into a space, keep blank
    // lines as paragraph breaks. Group stems pass preserveLines so
    // passage/list structure stays intact.
    safe = safe
      .replace(/\n{2,}/g, "\u0001")
      .replace(/\n/g, " ")
      .replace(/\u0001/g, "<br><br>");
  }
  return safe;
}

/** Plain-text summary for the Sheet / history: <sup>13</sup> -> ^13. */
function plainSummary(raw, maxLen = 120) {
  const plain = String(raw ?? "")
    .replace(/<sup>(.*?)<\/sup>/g, "^$1")
    .replace(/<sub>(.*?)<\/sub>/g, "_$1")
    .replace(/\s+/g, " ")
    .trim();
  return plain.slice(0, maxLen) + (plain.length > maxLen ? "..." : "");
}

function formatDuration(sec) {
  const m = String(Math.floor(sec / 60)).padStart(2, "0");
  const s = String(sec % 60).padStart(2, "0");
  return `${m}:${s}`;
}

function formatTimestampNow() {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

async function callGas(payload) {
  if (!isGasConfigured()) {
    throw new Error("尚未設定 GAS_URL");
  }
  const res = await fetch(GAS_URL, {
    method: "POST",
    headers: { "Content-Type": "text/plain;charset=utf-8" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw new Error(`HTTP ${res.status}`);
  }
  return await res.json();
}

// ============================================================
// 畫面切換
// ============================================================
const views = ["authView", "selectView", "quizView", "resultView", "historyView", "leaderboardView"];

function showView(viewId) {
  for (const id of views) {
    document.getElementById(id).classList.toggle("hidden", id !== viewId);
  }
  const topHeader = document.getElementById("topHeader");
  const isLoggedIn = Boolean(state.user);
  topHeader.classList.toggle("hidden", viewId === "authView" || !isLoggedIn);

  const backLoginBtn = document.getElementById("lbBackToLoginBtn");
  if (backLoginBtn) backLoginBtn.classList.toggle("hidden", isLoggedIn);

  document.getElementById("navExamBtn").classList.toggle("active", viewId === "selectView" || viewId === "quizView" || viewId === "resultView");
  document.getElementById("navHistoryBtn").classList.toggle("active", viewId === "historyView");
  const navLbBtn = document.getElementById("navLeaderboardBtn");
  if (navLbBtn) navLbBtn.classList.toggle("active", viewId === "leaderboardView");
  // 畫筆計算只在作答與檢討畫面出現；切換畫面時先退出畫筆模式，
  // 避免畫布擋住新畫面的操作（筆跡保留，重新開啟還在）。
  const drawBtn = document.getElementById("drawToggleBtn");
  if (drawBtn) {
    drawBtn.classList.toggle(
      "hidden", viewId !== "quizView" && viewId !== "resultView");
  }
  if (typeof setDrawMode === "function") setDrawMode(false);
}

// ============================================================
// 初始化與題庫載入
// ============================================================
async function loadExamsData() {
  const res = await fetch("data/manifest.json", { cache: "no-cache" });
  if (!res.ok) throw new Error("manifest HTTP " + res.status);
  state.manifest = await res.json();
  state.exams = state.manifest.exams || [];
  populateSelectors();
}

function populateSelectors() {
  const years = [...new Set(state.exams.map((e) => e.year))].sort().reverse();
  const cats = state.manifest.categories || [];
  document.getElementById("categorySelect").innerHTML = cats
    .map((c) => `<option value="${c.code}">${c.code} ${escapeHtml(c.name)}</option>`).join("");
  document.getElementById("categorySelect").value = "09";
  document.getElementById("yearSelect").innerHTML = years
    .map((y) => `<option value="${y}">${y} 學年度</option>`).join("");
  document.getElementById("filterYear").innerHTML =
    '<option value="all">全部學年度</option>' +
    years.map((y) => `<option value="${y}">${y} 學年度</option>`).join("");
  const subjects = [...new Set(state.exams.map((e) => e.subjectShort))];
  document.getElementById("filterSubject").innerHTML =
    '<option value="all">全部科目</option>' +
    subjects.map((s) => `<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`).join("");
  populateSubjects();
}

function populateSubjects() {
  const cat = document.getElementById("categorySelect").value;
  const year = document.getElementById("yearSelect").value;
  const list = state.exams.filter((e) => e.categoryCode === cat && e.year === year);
  const sel = document.getElementById("subjectSelect");
  const prev = sel.value;
  sel.innerHTML = list.map((e) =>
    `<option value="${e.subjectCode}">${escapeHtml(e.subjectShort)}：${escapeHtml(e.subjectFullName)}</option>`).join("");
  if (list.some((e) => e.subjectCode === prev)) sel.value = prev;
}

async function loadFullExam(meta) {
  if (!meta) return null;
  if (state.examCache[meta.id]) return state.examCache[meta.id];
  const res = await fetch(meta.path);
  if (!res.ok) throw new Error("試卷載入失敗 HTTP " + res.status);
  const exam = await res.json();
  state.examCache[meta.id] = exam;
  return exam;
}

// ---------- Font size toggle （小/中/大，記住選擇） ----------
const FONT_SIZE_KEY = "tve_font_size";

function applyFontSize(size) {
  const valid = ["small", "medium", "large"].includes(size) ? size : "medium";
  if (valid === "medium") {
    delete document.documentElement.dataset.fontSize;
  } else {
    document.documentElement.dataset.fontSize = valid;
  }
  document.querySelectorAll(".font-size-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.fontSize === valid);
  });
  try {
    localStorage.setItem(FONT_SIZE_KEY, valid);
  } catch (e) {}
}

function initFontSizeToggle() {
  let saved = "medium";
  try {
    saved = localStorage.getItem(FONT_SIZE_KEY) || "medium";
  } catch (e) {}
  applyFontSize(saved);
  document.querySelectorAll(".font-size-btn").forEach((btn) => {
    btn.addEventListener("click", () => applyFontSize(btn.dataset.fontSize));
  });
}

// ============================================================
// 畫筆計算工具（作答時在畫面上計算／塗寫）
// 全螢幕透明 canvas 疊在題目上方；「完成」後筆記留在畫面上
// 但 pointer-events:none，完全不擋作答與捲動，可隱藏／顯示；
// 開啟時 touch-action:none 防止畫圖時捲動頁面。筆跡以 stroke
// 陣列保存，resize 時依比例重繪；只有「一鍵清除」會清掉。
// ============================================================
const drawState = {
  on: false, tool: "pen", color: "#1e293b", size: 4,
  strokes: [], current: null, w: 0, h: 0, notesVisible: true,
};

function inDrawView() {
  return !document.getElementById("quizView").classList.contains("hidden")
    || !document.getElementById("resultView").classList.contains("hidden");
}

// 「完成」後筆記留在畫面上（不可互動、不擋作答與捲動），
// 可用「隱藏筆記／顯示筆記」切換；重新開啟畫筆一定顯示。
function refreshDrawOverlay() {
  const canvas = drawCanvasEl();
  const notesBtn = document.getElementById("drawNotesBtn");
  if (!canvas) return;
  const showNotes = !drawState.on && drawState.strokes.length > 0
    && drawState.notesVisible && inDrawView();
  canvas.classList.toggle("hidden", !(drawState.on || showNotes));
  canvas.classList.toggle("notes-overlay", showNotes);
  if (notesBtn) {
    const showBtn = !drawState.on && drawState.strokes.length > 0 && inDrawView();
    notesBtn.classList.toggle("hidden", !showBtn);
    notesBtn.textContent = drawState.notesVisible ? "👁️ 隱藏筆記" : "🙈 顯示筆記";
    notesBtn.setAttribute("aria-pressed", drawState.notesVisible ? "true" : "false");
  }
}

function drawCanvasEl() { return document.getElementById("drawCanvas"); }

function resizeDrawCanvas() {
  const canvas = drawCanvasEl();
  if (!canvas) return;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const w = window.innerWidth, h = window.innerHeight;
  const sx = drawState.w ? w / drawState.w : 1;
  const sy = drawState.h ? h / drawState.h : 1;
  if (sx !== 1 || sy !== 1) {
    for (const st of drawState.strokes) {
      st.points = st.points.map(([x, y]) => [x * sx, y * sy]);
    }
  }
  drawState.w = w; drawState.h = h;
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  redrawStrokes();
}

function redrawStrokes() {
  const canvas = drawCanvasEl();
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, drawState.w, drawState.h);
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  for (const st of drawState.strokes) {
    ctx.globalCompositeOperation =
      st.tool === "eraser" ? "destination-out" : "source-over";
    ctx.strokeStyle = st.color;
    ctx.lineWidth = st.tool === "eraser" ? st.size * 6 : st.size;
    ctx.beginPath();
    st.points.forEach(([x, y], i) => {
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    if (st.points.length === 1) {
      ctx.lineTo(st.points[0][0] + 0.1, st.points[0][1] + 0.1);
    }
    ctx.stroke();
  }
  ctx.globalCompositeOperation = "source-over";
}

function setDrawMode(on) {
  drawState.on = on;
  if (on) drawState.notesVisible = true;
  const canvas = drawCanvasEl();
  const toolbar = document.getElementById("drawToolbar");
  const toggle = document.getElementById("drawToggleBtn");
  if (!canvas || !toolbar || !toggle) return;
  toolbar.classList.toggle("hidden", !on);
  toggle.classList.toggle("hidden", on || !inDrawView());
  toggle.setAttribute("aria-pressed", on ? "true" : "false");
  refreshDrawOverlay();
  if (on) resizeDrawCanvas();
}

function initDrawTool() {
  const canvas = drawCanvasEl();
  if (!canvas) return;
  document.getElementById("drawToggleBtn")
    .addEventListener("click", () => setDrawMode(true));
  document.getElementById("drawCloseBtn")
    .addEventListener("click", () => setDrawMode(false));
  document.getElementById("drawClearBtn").addEventListener("click", () => {
    drawState.strokes = [];
    drawState.current = null;
    redrawStrokes();
    refreshDrawOverlay();
  });
  const notesBtn = document.getElementById("drawNotesBtn");
  if (notesBtn) {
    notesBtn.addEventListener("click", () => {
      drawState.notesVisible = !drawState.notesVisible;
      refreshDrawOverlay();
    });
  }
  document.querySelectorAll("[data-draw-tool]").forEach((btn) => {
    btn.addEventListener("click", () => {
      drawState.tool = btn.dataset.drawTool;
      document.querySelectorAll("[data-draw-tool]").forEach((b) =>
        b.classList.toggle("active", b === btn));
    });
  });
  document.querySelectorAll("[data-draw-color]").forEach((btn) => {
    btn.addEventListener("click", () => {
      drawState.color = btn.dataset.drawColor;
      drawState.tool = "pen";
      document.querySelectorAll("[data-draw-color]").forEach((b) =>
        b.classList.toggle("active", b === btn));
      document.querySelectorAll("[data-draw-tool]").forEach((b) =>
        b.classList.toggle("active", b.dataset.drawTool === "pen"));
    });
  });
  document.querySelectorAll("[data-draw-size]").forEach((btn) => {
    btn.addEventListener("click", () => {
      drawState.size = Number(btn.dataset.drawSize) || 4;
      document.querySelectorAll("[data-draw-size]").forEach((b) =>
        b.classList.toggle("active", b === btn));
    });
  });
  const pos = (e) => [e.clientX, e.clientY];
  canvas.addEventListener("pointerdown", (e) => {
    if (!drawState.on) return;
    e.preventDefault();
    canvas.setPointerCapture(e.pointerId);
    drawState.current = {
      tool: drawState.tool, color: drawState.color,
      size: drawState.size, points: [pos(e)],
    };
    drawState.strokes.push(drawState.current);
    redrawStrokes();
  });
  canvas.addEventListener("pointermove", (e) => {
    if (!drawState.on || !drawState.current) return;
    e.preventDefault();
    const events = e.getCoalescedEvents ? e.getCoalescedEvents() : [e];
    for (const ev of events) drawState.current.points.push(pos(ev));
    redrawStrokes();
  });
  const endStroke = () => { drawState.current = null; };
  canvas.addEventListener("pointerup", endStroke);
  canvas.addEventListener("pointercancel", endStroke);
  window.addEventListener("resize", () => {
    if (drawState.on || drawState.strokes.length > 0) resizeDrawCanvas();
  });
}


/* 手機直向：題號導覽預設收合，點按展開（桌機永遠展開，見 CSS） */
function initNavToggle() {
  const btn = document.getElementById("navToggleBtn");
  const sidebar = document.getElementById("quizSidebar");
  if (!btn || !sidebar) return;
  btn.addEventListener("click", () => {
    const open = sidebar.classList.toggle("nav-open");
    btn.setAttribute("aria-expanded", open ? "true" : "false");
  });
}

function initApp() {
  initFontSizeToggle();
  initDrawTool();
  initNavToggle();
  loadExamsData().then(() => {
    bindEvents();

    if (!isGasConfigured()) {
      document.getElementById("gasWarningBanner").classList.remove("hidden");
    }

    const saved = sessionStorage.getItem(SESSION_USER_KEY);
    if (saved) {
      try {
        state.user = JSON.parse(saved);
        onLoginSuccess();
        return;
      } catch (e) {
        sessionStorage.removeItem(SESSION_USER_KEY);
      }
    }
    showView("authView");
  }).catch((err) => {
    alert("題庫資料載入失敗：" + err.message);
  });
}

// ============================================================
// 登入 / 註冊
// ============================================================
function setAuthMode(mode) {
  state.authMode = mode;
  document.getElementById("tabLogin").classList.toggle("active", mode === "login");
  document.getElementById("tabRegister").classList.toggle("active", mode === "register");
  document.getElementById("nameGroup").classList.toggle("hidden", mode === "login");
  document.getElementById("authName").required = mode === "register";
  document.getElementById("authSubmitBtn").textContent = mode === "login" ? "登入系統" : "註冊並登入";
  hideAuthError();
}

function showAuthError(msg) {
  const el = document.getElementById("authError");
  el.textContent = msg;
  el.classList.remove("hidden");
}

function hideAuthError() {
  document.getElementById("authError").classList.add("hidden");
}

async function handleAuthSubmit(e) {
  e.preventDefault();
  hideAuthError();

  const account = document.getElementById("authAccount").value.trim();
  const password = document.getElementById("authPassword").value.trim();
  const name = document.getElementById("authName").value.trim();

  if (!account || !password || (state.authMode === "register" && !name)) {
    showAuthError("請完整填寫所有欄位");
    return;
  }

  if (!isGasConfigured()) {
    showAuthError("尚未設定 GAS_URL，請先設定 Google Apps Script 網址，或點選下方「離線體驗模式」。");
    return;
  }

  const btn = document.getElementById("authSubmitBtn");
  btn.disabled = true;
  btn.textContent = state.authMode === "login" ? "驗證中..." : "註冊中...";

  try {
    const payload = state.authMode === "login"
      ? { action: "login", account, password }
      : { action: "register", account, password, name };

    const res = await callGas(payload);
    if (res.status !== "success") {
      showAuthError(res.message || "操作失敗，請稍後再試");
      return;
    }

    state.user = {
      account: res.account || account,
      name: res.name || name || account,
      isDemo: false,
    };
    sessionStorage.setItem(SESSION_USER_KEY, JSON.stringify(state.user));
    await onLoginSuccess();
  } catch (err) {
    showAuthError("連線失敗：" + err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = state.authMode === "login" ? "登入系統" : "註冊並登入";
  }
}

async function handleDemoLogin() {
  state.user = { account: "demo", name: "體驗學生（離線）", isDemo: true };
  sessionStorage.setItem(SESSION_USER_KEY, JSON.stringify(state.user));
  await onLoginSuccess();
}

async function onLoginSuccess() {
  document.getElementById("userGreeting").textContent = `${state.user.name}（${state.user.account}）`;
  await fetchHistory();
  renderSelectView();
  showView("selectView");
}

function handleLogout() {
  stopTimer();
  sessionStorage.removeItem(SESSION_USER_KEY);
  state.user = null;
  state.history = [];
  state.currentExam = null;
  document.getElementById("authForm").reset();
  showView("authView");
}

// ============================================================
// 歷史紀錄讀取與計算
// ============================================================
async function fetchHistory() {
  if (!state.user) return;
  if (state.user.isDemo || !isGasConfigured()) {
    try {
      const raw = localStorage.getItem(DEMO_HISTORY_KEY);
      state.history = raw ? JSON.parse(raw) : [];
    } catch {
      state.history = [];
    }
    return;
  }

  try {
    const res = await callGas({ action: "getHistory", account: state.user.account });
    if (res.status === "success" && Array.isArray(res.records)) {
      state.history = res.records;
    }
  } catch (err) {
    console.warn("讀取歷史紀錄失敗：", err);
  }
}

function getExamHistoryStats(examTitle) {
  const matched = state.history.filter((r) => r.exam_title === examTitle);
  if (matched.length === 0) {
    return { practiced: false, count: 0, bestScore: null };
  }
  const bestScore = Math.max(...matched.map((r) => Number(r.score) || 0));
  return { practiced: true, count: matched.length, bestScore };
}

// ============================================================
// 試卷選擇畫面
// ============================================================
function getSelectedExam() {
  const cat = document.getElementById("categorySelect").value;
  const year = document.getElementById("yearSelect").value;
  const subjectCode = document.getElementById("subjectSelect").value;
  return state.exams.find((e) => e.categoryCode === cat && e.year === year && e.subjectCode === subjectCode);
}

// 官方原卷 PDF 連結：優先用 manifest 帶的 sourceExamPdf，
// 舊 manifest 沒有時依官方 downloader 規則組（檔名 base64）。
function officialPdfUrl(exam) {
  const name = `${exam.year}-4y-${exam.categoryCode}-${exam.subjectCode}.pdf`;
  return `https://web1.tcte.edu.tw/EXAM/${exam.year}_4y/downloader.php?obj=${btoa(name)}`;
}

function renderSelectView() {
  const exam = getSelectedExam();
  const statusBox = document.getElementById("selectedExamStatus");
  if (exam) {
    const stats = getExamHistoryStats(exam.title);
    const badgeHtml = stats.practiced
      ? `<span class="badge badge-green">已練習 ${stats.count} 次・最高分 ${stats.bestScore} 分</span>`
      : `<span class="badge badge-gray">尚未作答</span>`;
    statusBox.innerHTML = `
      <div>
        <strong>${escapeHtml(exam.title)}</strong>
        <div class="muted">${escapeHtml(exam.subjectFullName)}（共 ${exam.totalQuestions} 題）</div>
      </div>
      <div>${badgeHtml}</div>
      ${exam.examType === "practical" ? `<div class="muted">術科試題，無標準答案，請點下方按鈕查看官方原卷練習。</div>
      <div style="margin-top:0.5rem;"><a class="btn btn-primary" href="${escapeHtml(exam.sourceExamPdf || officialPdfUrl(exam))}" target="_blank" rel="noopener">查看官方原卷 PDF</a></div>` : ""}
      ${exam.flaggedQuestions ? `<div class="muted">本卷有 ${exam.flaggedQuestions} 題含圖表／公式，作答時請對照官方原卷。</div>` : ""}
    `;
    const startBtn = document.getElementById("startExamBtn");
    startBtn.disabled = exam.examType === "practical";
    startBtn.textContent = exam.examType === "practical"
      ? "術科無標準答案（請看官方原卷）"
      : `開始作答（共 ${exam.totalQuestions} 題）`;
  }

  const grid = document.getElementById("examOverviewGrid");
  const cat = document.getElementById("categorySelect").value;
  grid.innerHTML = state.exams.filter((ex) => ex.categoryCode === cat).map((ex) => {
    const stats = getExamHistoryStats(ex.title);
    const statusTag = stats.practiced
      ? `<span class="badge badge-green">最高 ${stats.bestScore} 分</span>`
      : `<span class="badge badge-gray">未作答</span>`;
    return `
      <div class="overview-item" data-category="${ex.categoryCode}" data-year="${ex.year}" data-subject="${ex.subjectCode}">
        <div class="overview-title">${escapeHtml(ex.title)}</div>
        <div class="overview-meta">
          <span>${ex.totalQuestions} 題</span>
          ${statusTag}
        </div>
      </div>
    `;
  }).join("");

  grid.querySelectorAll(".overview-item").forEach((el) => {
    el.addEventListener("click", () => {
      document.getElementById("categorySelect").value = el.dataset.category;
      document.getElementById("yearSelect").value = el.dataset.year;
      populateSubjects();
      document.getElementById("subjectSelect").value = el.dataset.subject;
      renderSelectView();
    });
  });
}

// ============================================================
// 測驗作答畫面
// ============================================================
function startExam(exam) {
  if (!exam) return;
  state.currentExam = exam;
  state.answers = {};
  state.currentIndex = 0;
  state.timerSeconds = 0;

  document.getElementById("quizExamTitle").textContent = exam.title;
  const refBtn = document.getElementById("referenceBtn");
  const refPanel = document.getElementById("referencePanel");
  refPanel.classList.add("hidden");
  if (exam.referenceImage) {
    document.getElementById("referenceImg").src = exam.referenceImage;
    document.getElementById("referenceLink").href = exam.referenceImage;
    refBtn.classList.remove("hidden");
  } else {
    refBtn.classList.add("hidden");
  }
  document.getElementById("quizStudentName").textContent = `作答學生：${state.user.name}`;
  updateQuizProgress();
  renderQuestionNav();
  renderQuestionArea();
  startTimer();
  showView("quizView");
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function startTimer() {
  stopTimer();
  const badge = document.getElementById("quizTimerBadge");
  badge.textContent = "00:00";
  state.timerHandle = setInterval(() => {
    state.timerSeconds += 1;
    badge.textContent = formatDuration(state.timerSeconds);
  }, 1000);
}

function stopTimer() {
  if (state.timerHandle) {
    clearInterval(state.timerHandle);
    state.timerHandle = null;
  }
}

function updateQuizProgress() {
  const total = state.currentExam.questions.length;
  const answeredCount = Object.keys(state.answers).length;
  document.getElementById("quizProgressBadge").textContent = `已作答 ${answeredCount} / ${total}`;
}

function renderQuestionNav() {
  const grid = document.getElementById("questionNavGrid");
  const qs = state.currentExam.questions;
  grid.innerHTML = qs.map((q, idx) => {
    const isAnswered = Boolean(state.answers[q.number]);
    const isCurrent = state.viewMode === "single" && idx === state.currentIndex;
    const cls = ["q-nav-btn", isAnswered ? "answered" : "", isCurrent ? "current" : ""].filter(Boolean).join(" ");
    return `<button type="button" class="${cls}" data-idx="${idx}">${q.number}</button>`;
  }).join("");

  grid.querySelectorAll(".q-nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.dataset.idx);
      state.currentIndex = idx;
      if (state.viewMode === "single") {
        renderQuestionNav();
        renderQuestionArea();
        window.scrollTo({ top: 0, behavior: "smooth" });
      } else {
        const target = document.getElementById(`q-card-${idx}`);
        if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    });
  });
}

function questionImageHtml(q, opts = {}) {
  const imgs = [];
  if (q.groupImage && !opts.hideGroupImage) imgs.push([q.groupImage, "題組圖表（官方原卷裁切）"]);
  if (q.image) imgs.push([q.image, `第 ${q.number} 題圖表（官方原卷裁切）`]);
  return imgs.map(([src, alt]) => `
    <a class="question-image-link" href="${src}" target="_blank" rel="noopener" title="點圖放大">
      <img class="question-image" src="${src}" alt="${alt}" loading="lazy" />
    </a>`).join("");
}

function buildQuestionCardHtml(q, idx, showPager, opts = {}) {
  const selected = state.answers[q.number] || "";
  // 有題目裁圖時，裁圖已含完整題幹與選項，隱藏擷取的亂碼文字，只留字母按鈕作答。
  const hasCrop = Boolean(q.image);
  // 題組文字只在沒有題組裁圖時顯示（有圖時文字多為亂碼且與圖重複）。
  const groupHtml = q.groupStem && !q.groupImage
    ? `<div class="group-stem-box">${formatQuestionText(q.groupStem, true)}</div>`
    : "";

  const optionsHtml = ["A", "B", "C", "D"].map((key) => {
    const isSel = selected === key;
    if (hasCrop) {
      return `
      <label class="option-label letter-only ${isSel ? "selected" : ""}" aria-label="選項 ${key}">
        <input type="radio" name="q_${q.number}" value="${key}" ${isSel ? "checked" : ""} data-qnum="${q.number}" />
        <span class="option-letter">${key}</span>
      </label>
    `;
    }
    return `
      <label class="option-label ${isSel ? "selected" : ""}">
        <input type="radio" name="q_${q.number}" value="${key}" ${isSel ? "checked" : ""} data-qnum="${q.number}" />
        <span class="option-key">(${key})</span>
        <span>${formatQuestionText(q.options[key] || "")}</span>
      </label>
    `;
  }).join("");

  const total = state.currentExam.questions.length;
  const pagerHtml = showPager ? `
    <div class="question-pager">
      <button type="button" class="btn btn-outline prev-q-btn" ${idx === 0 ? "disabled" : ""}>← 上一題</button>
      <button type="button" class="btn btn-primary next-q-btn" ${idx === total - 1 ? "disabled" : ""}>下一題 →</button>
    </div>
  ` : "";

  return `
    <article id="q-card-${idx}" class="question-card">
      ${groupHtml}
      ${questionImageHtml(q, opts)}
      ${(q.qualityFlags && q.qualityFlags.length) ? `<div class="figure-note">${q.image || q.groupImage ? "上圖為官方原卷裁切，點圖可放大；" : "本題含圖表／公式或圖片選項，文字擷取可能不完整，請"}對照 <a href="${state.currentExam.sourceExamPdf}" target="_blank" rel="noopener">官方原卷 PDF</a>（第 ${(q.sourcePages || []).join("、")} 頁）。</div>` : ""}
      <div class="question-header">
        <span class="question-num-badge">第 ${q.number} 題</span>
      </div>
      ${hasCrop ? "" : `<div class="question-stem">${formatQuestionText(q.question)}</div>`}
      <div class="options-list${hasCrop ? " image-options" : ""}">${optionsHtml}</div>
      ${pagerHtml}
    </article>
  `;
}

function renderQuestionArea() {
  const container = document.getElementById("questionContainer");
  const qs = state.currentExam.questions;

  if (state.viewMode === "single") {
    container.innerHTML = buildQuestionCardHtml(qs[state.currentIndex], state.currentIndex, true);
  } else {
    // 全卷瀏覽：同一題組圖只在該題組第一題顯示，避免每題重複同一張圖。
    let prevGroupImage = "";
    container.innerHTML = qs.map((q, idx) => {
      const hideGroupImage = Boolean(q.groupImage) && q.groupImage === prevGroupImage;
      prevGroupImage = q.groupImage || "";
      return buildQuestionCardHtml(q, idx, false, { hideGroupImage });
    }).join("");
  }

  container.querySelectorAll('input[type="radio"]').forEach((input) => {
    input.addEventListener("change", () => {
      const qNum = Number(input.dataset.qnum);
      state.answers[qNum] = input.value;

      // 更新選項高亮樣式
      const list = input.closest(".options-list");
      list.querySelectorAll(".option-label").forEach((lbl) => lbl.classList.remove("selected"));
      input.closest(".option-label").classList.add("selected");

      updateQuizProgress();
      renderQuestionNav();
    });
  });

  const prevBtn = container.querySelector(".prev-q-btn");
  if (prevBtn) {
    prevBtn.addEventListener("click", () => {
      if (state.currentIndex > 0) {
        state.currentIndex -= 1;
        renderQuestionNav();
        renderQuestionArea();
        window.scrollTo({ top: 0, behavior: "smooth" });
      }
    });
  }

  const nextBtn = container.querySelector(".next-q-btn");
  if (nextBtn) {
    nextBtn.addEventListener("click", () => {
      if (state.currentIndex < qs.length - 1) {
        state.currentIndex += 1;
        renderQuestionNav();
        renderQuestionArea();
        window.scrollTo({ top: 0, behavior: "smooth" });
      }
    });
  }
}

function toggleQuizViewMode() {
  state.viewMode = state.viewMode === "single" ? "all" : "single";
  document.getElementById("toggleViewModeBtn").textContent =
    state.viewMode === "single" ? "切換為全卷瀏覽" : "切換為逐題作答";
  renderQuestionNav();
  renderQuestionArea();
}

// ============================================================
// 交卷、計分與雲端同步
// ============================================================
function isAnswerCorrect(selected, officialAnswer) {
  if (!selected) return false;
  if (officialAnswer === "送分" || officialAnswer === "一律給分") return true;
  return officialAnswer.includes(selected);
}

function formatOfficialAnswer(ans) {
  if (ans.length > 1 && /^[A-D]+$/.test(ans)) {
    return ans.split("").join(" 或 ");
  }
  return ans;
}

async function handleSubmitExam() {
  const qs = state.currentExam.questions;
  const unanswered = qs.filter((q) => !state.answers[q.number]).map((q) => q.number);

  if (unanswered.length > 0) {
    const preview = unanswered.slice(0, 10).join("、") + (unanswered.length > 10 ? " 等" : "");
    const ok = confirm(`您還有 ${unanswered.length} 題尚未作答（第 ${preview} 題）。確定要直接交卷嗎？`);
    if (!ok) return;
  }

  stopTimer();

  let correctCount = 0;
  const wrongList = [];

  for (const q of qs) {
    const selected = state.answers[q.number] || "";
    if (isAnswerCorrect(selected, q.answer)) {
      correctCount += 1;
    } else {
      wrongList.push({
        number: q.number,
        summary: plainSummary(q.question),
        fullQuestion: q.question,
        groupStem: q.groupStem || "",
        options: q.options,
        selected: selected || "未作答",
        correct: q.answer,
        image: q.image || "",
        groupImage: q.groupImage || "",
      });
    }
  }

  const total = qs.length;
  const score = Math.round((correctCount / total) * 100);
  const accuracy = Math.round((correctCount / total) * 100);

  // 渲染結果畫面
  document.getElementById("resultExamTitle").textContent = state.currentExam.title;
  document.getElementById("resultScore").textContent = score;
  document.getElementById("resultCorrect").textContent = correctCount;
  document.getElementById("resultTotal").textContent = `/ ${total} 題`;
  document.getElementById("resultWrongCount").textContent = wrongList.length;
  document.getElementById("resultAccuracy").textContent = `${accuracy}%`;
  document.getElementById("wrongListSubtitle").textContent =
    wrongList.length === 0 ? "太棒了！本卷全數答對！" : `共 ${wrongList.length} 題待訂正`;

  const wrongContainer = document.getElementById("resultWrongList");
  if (wrongList.length === 0) {
    wrongContainer.innerHTML = `<div class="alert" style="background:var(--success-light);color:var(--success);border:1px solid #bbf7d0;">恭喜滿分！本次測驗沒有錯題。</div>`;
  } else {
    wrongContainer.innerHTML = wrongList.map((w) => {
      // 有裁圖時選項文字多為亂碼，答案只顯示字母，內容看圖即可。
      const selText = w.selected === "未作答" ? "未作答"
        : w.image ? `(${w.selected})` : `(${w.selected}) ${w.options[w.selected] || ""}`;
      const corrAnsLabel = formatOfficialAnswer(w.correct);
      const corrText = !w.image && w.correct.length === 1 && w.options[w.correct]
        ? `(${w.correct}) ${w.options[w.correct]}`
        : corrAnsLabel;
      return `
        <div class="wrong-item">
          <div class="wrong-item-header">
            <span class="question-num-badge">第 ${w.number} 題</span>
          </div>
          ${w.groupStem && !w.groupImage ? `<div class="group-stem-box">${formatQuestionText(w.groupStem, true)}</div>` : ""}
          ${questionImageHtml(w)}
          ${w.image ? "" : `<div class="question-stem" style="margin-bottom:0.5rem;">${formatQuestionText(w.fullQuestion)}</div>`}
          <div class="wrong-answers-row">
            <span class="ans-pill ans-wrong">您的答案：${formatQuestionText(selText)}</span>
            <span class="ans-pill ans-correct">標準答案：${formatQuestionText(corrText)}</span>
          </div>
        </div>
      `;
    }).join("");
  }

  showView("resultView");
  window.scrollTo({ top: 0, behavior: "smooth" });

  // 準備上傳至 Google 試算表的精簡明細
  const compactWrongDetails = wrongList.map((w) => ({
    number: w.number,
    summary: w.summary,
    selected: w.selected,
    correct: w.correct,
    ...(w.image ? { image: w.image } : {}),
    ...(w.groupImage ? { groupImage: w.groupImage } : {}),
  }));

  const recordPayload = {
    action: "saveRecord",
    timestamp: formatTimestampNow(),
    account: state.user.account,
    name: state.user.name,
    exam_title: state.currentExam.title,
    score,
    total_questions: total,
    wrong_details: compactWrongDetails,
  };

  state.lastRecordPayload = recordPayload;
  await syncRecordToCloud(recordPayload);
}

async function syncRecordToCloud(recordPayload) {
  const badge = document.getElementById("syncStatusBadge");
  const retryBtn = document.getElementById("retrySyncBtn");
  retryBtn.classList.add("hidden");

  // 先更新本地記憶體中的 history 以便立即反映於總覽與歷史分頁
  const exists = state.history.some((r) => r.timestamp === recordPayload.timestamp && r.exam_title === recordPayload.exam_title);
  if (!exists) {
    state.history.unshift({
      timestamp: recordPayload.timestamp,
      account: recordPayload.account,
      name: recordPayload.name,
      exam_title: recordPayload.exam_title,
      score: recordPayload.score,
      total_questions: recordPayload.total_questions,
      wrong_details: recordPayload.wrong_details,
    });
  }

  if (state.user.isDemo || !isGasConfigured()) {
    localStorage.setItem(DEMO_HISTORY_KEY, JSON.stringify(state.history));
    badge.className = "sync-badge synced";
    badge.textContent = "已暫存於本機瀏覽器（離線模式）";
    return;
  }

  badge.className = "sync-badge syncing";
  badge.textContent = "正在同步至雲端...";

  try {
    const res = await callGas(recordPayload);
    if (res.status === "success") {
      badge.className = "sync-badge synced";
      badge.textContent = "紀錄已同步至雲端 ✓（排行榜已更新）";
      // 考完交卷後自動刷新雲端排行榜快取
      fetchLeaderboard(true).catch(() => {});
    } else {
      throw new Error(res.message || "雲端寫入失敗");
    }
  } catch (err) {
    badge.className = "sync-badge error";
    badge.textContent = `雲端同步失敗：${err.message}`;
    retryBtn.classList.remove("hidden");
  }
}

// ============================================================
// 個人歷史紀錄與錯題本分頁
// ============================================================
function getFilteredHistory() {
  const yearFilter = document.getElementById("filterYear").value;
  const subjFilter = document.getElementById("filterSubject").value;

  return state.history.filter((r) => {
    const title = r.exam_title || "";
    const matchYear = yearFilter === "all" || title.includes(yearFilter);
    const matchSubj = subjFilter === "all" || title.includes(subjFilter);
    return matchYear && matchSubj;
  });
}

function renderHistoryView() {
  const filtered = getFilteredHistory();

  // 統計卡片
  const totalAttempts = filtered.length;
  const avgScore = totalAttempts
    ? Math.round(filtered.reduce((s, r) => s + (Number(r.score) || 0), 0) / totalAttempts)
    : 0;
  const maxScore = totalAttempts
    ? Math.max(...filtered.map((r) => Number(r.score) || 0))
    : 0;
  const totalWrongs = filtered.reduce((s, r) => {
    const wd = Array.isArray(r.wrong_details) ? r.wrong_details.length : 0;
    return s + wd;
  }, 0);

  document.getElementById("historyStats").innerHTML = `
    <div class="score-box">
      <div class="score-label">練習次數</div>
      <div class="score-value">${totalAttempts}</div>
      <div class="score-unit">次</div>
    </div>
    <div class="score-box">
      <div class="score-label">平均分數</div>
      <div class="score-value">${avgScore}</div>
      <div class="score-unit">分</div>
    </div>
    <div class="score-box">
      <div class="score-label">最高分數</div>
      <div class="score-value">${maxScore}</div>
      <div class="score-unit">分</div>
    </div>
    <div class="score-box">
      <div class="score-label">累計錯題</div>
      <div class="score-value text-danger">${totalWrongs}</div>
      <div class="score-unit">題</div>
    </div>
  `;

  // 1. 作答成績紀錄面板
  const recordsPanel = document.getElementById("historyRecordsPanel");
  if (filtered.length === 0) {
    recordsPanel.innerHTML = `<p class="muted" style="padding:1rem 0;">目前沒有符合條件的作答紀錄。</p>`;
  } else {
    recordsPanel.innerHTML = `
      <div class="history-table-wrap">
        <table class="history-table">
          <thead>
            <tr>
              <th>作答時間</th>
              <th>試卷名稱</th>
              <th>得分</th>
              <th>錯題數</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            ${filtered.map((r, idx) => {
              const wrongs = Array.isArray(r.wrong_details) ? r.wrong_details : [];
              return `
                <tr>
                  <td>${escapeHtml(r.timestamp)}</td>
                  <td><strong>${escapeHtml(r.exam_title)}</strong></td>
                  <td><span class="badge ${r.score >= 60 ? "badge-green" : "badge-warning"}">${r.score} 分</span></td>
                  <td>${wrongs.length} 題</td>
                  <td>
                    ${wrongs.length > 0
                      ? `<button type="button" class="btn btn-outline btn-sm toggle-rec-detail" data-idx="${idx}">檢視錯題</button>`
                      : `<span class="muted">全對</span>`}
                  </td>
                </tr>
                <tr id="rec-detail-${idx}" class="hidden">
                  <td colspan="5">
                    <div class="record-detail-box">
                      ${wrongs.map((w) => `
                        <div style="margin-bottom:0.5rem;">
                          <strong>第 ${w.number} 題</strong>${w.image ? "" : `：${formatQuestionText(w.summary || "")}`}
                          <span class="ans-pill ans-wrong">選：${escapeHtml(w.selected)}</span>
                          <span class="ans-pill ans-correct">答：${escapeHtml(formatOfficialAnswer(w.correct || ""))}</span>
                          ${questionImageHtml(w)}
                        </div>
                      `).join("")}
                    </div>
                  </td>
                </tr>
              `;
            }).join("")}
          </tbody>
        </table>
      </div>
    `;

    recordsPanel.querySelectorAll(".toggle-rec-detail").forEach((btn) => {
      btn.addEventListener("click", () => {
        const row = document.getElementById(`rec-detail-${btn.dataset.idx}`);
        row.classList.toggle("hidden");
        btn.textContent = row.classList.contains("hidden") ? "檢視錯題" : "收合明細";
      });
    });
  }

  // 2. 歷次錯題清單面板
  const mistakesPanel = document.getElementById("historyMistakesPanel");
  const allMistakes = [];
  for (const r of filtered) {
    const wrongs = Array.isArray(r.wrong_details) ? r.wrong_details : [];
    for (const w of wrongs) {
      allMistakes.push({
        timestamp: r.timestamp,
        exam_title: r.exam_title,
        ...w,
      });
    }
  }

  if (allMistakes.length === 0) {
    mistakesPanel.innerHTML = `<p class="muted" style="padding:1rem 0;">目前沒有符合條件的錯題紀錄。</p>`;
  } else {
    mistakesPanel.innerHTML = `<div class="wrong-list">` + allMistakes.map((m) => `
      <div class="wrong-item">
        <div class="wrong-item-header">
          <div>
            <span class="badge badge-blue">${escapeHtml(m.exam_title)}</span>
            <span class="question-num-badge">第 ${m.number} 題</span>
          </div>
          <span class="muted">${escapeHtml(m.timestamp)}</span>
        </div>
        ${questionImageHtml(m)}
        ${m.image ? "" : `<div class="question-stem" style="margin-bottom:0.5rem;">${formatQuestionText(m.summary || "")}</div>`}
        <div class="wrong-answers-row">
          <span class="ans-pill ans-wrong">當時作答：${escapeHtml(m.selected)}</span>
          <span class="ans-pill ans-correct">標準答案：${escapeHtml(formatOfficialAnswer(m.correct || ""))}</span>
        </div>
      </div>
    `).join("") + `</div>`;
  }
}

// ============================================================
// 事件綁定
// ============================================================
function bindEvents() {
  document.getElementById("tabLogin").addEventListener("click", () => setAuthMode("login"));
  document.getElementById("tabRegister").addEventListener("click", () => setAuthMode("register"));
  document.getElementById("authForm").addEventListener("submit", handleAuthSubmit);
  document.getElementById("demoLoginBtn").addEventListener("click", handleDemoLogin);
  document.getElementById("logoutBtn").addEventListener("click", handleLogout);

  document.getElementById("navExamBtn").addEventListener("click", () => {
    stopTimer();
    renderSelectView();
    showView("selectView");
  });

  document.getElementById("navHistoryBtn").addEventListener("click", async () => {
    stopTimer();
    renderHistoryView();
    showView("historyView");
  });

  document.getElementById("navLeaderboardBtn").addEventListener("click", () => {
    stopTimer();
    openLeaderboardView();
  });

  const authLbBtn = document.getElementById("authLeaderboardBtn");
  if (authLbBtn) {
    authLbBtn.addEventListener("click", () => openLeaderboardView());
  }

  const lbBackBtn = document.getElementById("lbBackToLoginBtn");
  if (lbBackBtn) {
    lbBackBtn.addEventListener("click", () => showView("authView"));
  }

  const goLbBtn = document.getElementById("goToLeaderboardBtn");
  if (goLbBtn) {
    goLbBtn.addEventListener("click", () => {
      const curTitle = state.currentExam ? state.currentExam.title : "";
      const curSub = normalizeTveSubjectLabel(curTitle);
      openLeaderboardView(curSub, true);
    });
  }

  const lbCatEl = document.getElementById("lbCategoryFilter");
  if (lbCatEl) {
    lbCatEl.addEventListener("change", (e) => {
      state.lbCategory = e.target.value;
      state.lbSelectedKey = "";
      renderLeaderboardView();
    });
  }

  document.getElementById("refreshLeaderboardBtn").addEventListener("click", async () => {
    const btn = document.getElementById("refreshLeaderboardBtn");
    btn.disabled = true;
    btn.textContent = "更新中...";
    await fetchLeaderboard(true);
    renderLeaderboardView();
    btn.disabled = false;
    btn.textContent = "🔄 重新整理榜單";
  });

  document.getElementById("lbTabSubject").addEventListener("click", () => {
    state.lbMode = "subject";
    state.lbSelectedKey = "";
    renderLeaderboardView();
  });

  document.getElementById("lbTabExam").addEventListener("click", () => {
    state.lbMode = "exam";
    state.lbSelectedKey = "";
    renderLeaderboardView();
  });

  document.getElementById("lbScopeSelect").addEventListener("change", (e) => {
    state.lbSelectedKey = e.target.value;
    renderLeaderboardTableOnly();
  });

  document.getElementById("categorySelect").addEventListener("change", () => { populateSubjects(); renderSelectView(); });
  document.getElementById("yearSelect").addEventListener("change", () => { populateSubjects(); renderSelectView(); });
  document.getElementById("subjectSelect").addEventListener("change", renderSelectView);
  document.getElementById("startExamBtn").addEventListener("click", async () => {
    const btn = document.getElementById("startExamBtn");
    btn.disabled = true;
    try {
      const exam = await loadFullExam(getSelectedExam());
      if (exam && exam.examType !== "practical") startExam(exam);
    } catch (err) {
      alert(err.message);
    } finally {
      btn.disabled = false;
      renderSelectView();
    }
  });

  document.getElementById("toggleViewModeBtn").addEventListener("click", toggleQuizViewMode);
  document.getElementById("referenceBtn").addEventListener("click", () => {
    document.getElementById("referencePanel").classList.toggle("hidden");
  });
  document.getElementById("quitExamBtn").addEventListener("click", () => {
    if (Object.keys(state.answers).length > 0) {
      if (!confirm("確定要離開目前測驗嗎？作答進度將不會保存。")) return;
    }
    stopTimer();
    renderSelectView();
    showView("selectView");
  });
  document.getElementById("submitExamBtn").addEventListener("click", handleSubmitExam);

  document.getElementById("retrySyncBtn").addEventListener("click", () => {
    if (state.lastRecordPayload) syncRecordToCloud(state.lastRecordPayload);
  });
  document.getElementById("retakeExamBtn").addEventListener("click", () => {
    startExam(state.currentExam);
  });
  document.getElementById("backToSelectBtn").addEventListener("click", () => {
    renderSelectView();
    showView("selectView");
  });
  document.getElementById("goToHistoryBtn").addEventListener("click", () => {
    renderHistoryView();
    showView("historyView");
  });

  document.getElementById("filterYear").addEventListener("change", renderHistoryView);
  document.getElementById("filterSubject").addEventListener("change", renderHistoryView);
  document.getElementById("refreshHistoryBtn").addEventListener("click", async () => {
    const btn = document.getElementById("refreshHistoryBtn");
    btn.disabled = true;
    btn.textContent = "同步中...";
    await fetchHistory();
    renderHistoryView();
    btn.disabled = false;
    btn.textContent = "重新整理雲端紀錄";
  });

  document.getElementById("subTabRecords").addEventListener("click", () => {
    document.getElementById("subTabRecords").classList.add("active");
    document.getElementById("subTabMistakes").classList.remove("active");
    document.getElementById("historyRecordsPanel").classList.remove("hidden");
    document.getElementById("historyMistakesPanel").classList.add("hidden");
  });

  document.getElementById("subTabMistakes").addEventListener("click", () => {
    document.getElementById("subTabMistakes").classList.add("active");
    document.getElementById("subTabRecords").classList.remove("active");
    document.getElementById("historyMistakesPanel").classList.remove("hidden");
    document.getElementById("historyRecordsPanel").classList.add("hidden");
  });
}

document.addEventListener("DOMContentLoaded", initApp);

// ============================================================
// 🏆 統測各科英雄排行榜（Top 10，明確區分群別專業一/二與數學A/B/C）
// ============================================================
function normalizeTveSubjectLabel(rawTitleOrSubject) {
  let sub = String(rawTitleOrSubject || "").replace(/^\d+學年度\s*/, "").trim();
  if (sub === "專業一" || sub === "專業二") return "商業與管理群 " + sub;
  if (/^(國文|英文|數學\([ABC]\))$/.test(sub)) return "共同科目 " + sub;
  return sub;
}

function splitTveGroupAndSubject(fullSub) {
  const norm = normalizeTveSubjectLabel(fullSub);
  const parts = norm.split(/\s+/);
  if (parts.length >= 2) {
    return { group: parts[0], shortSubject: parts.slice(1).join(" "), full: norm };
  }
  return { group: "共同科目", shortSubject: norm, full: norm };
}

function formatTveSubjectDisplay(fullSub) {
  const { group, shortSubject } = splitTveGroupAndSubject(fullSub);
  return `【${group}】${shortSubject}`;
}

function normalizeLeaderboardResponse(raw) {
  if (!raw || raw.status !== "success") return raw;
  const bySubject = {};
  const byExam = {};
  const subjectMap = {};
  const examMap = {};

  const ingestRow = (row) => {
    const normSub = normalizeTveSubjectLabel(row.subject || row.exam_title);
    const { group, shortSubject } = splitTveGroupAndSubject(normSub);
    const rawEx = String(row.exam_title || "");
    const normEx = /^\d+學年度\s+/.test(rawEx)
      ? rawEx.replace(/^(\d+學年度)\s+.+$/, `$1 ${normSub}`)
      : (rawEx || normSub);
    const item = { ...row, subject: normSub, group, short_subject: shortSubject, exam_title: normEx };
    const sk = String(item.name || "").toLowerCase();

    if (!bySubject[normSub]) bySubject[normSub] = {};
    const c1 = bySubject[normSub][sk];
    if (!c1 || item.score > c1.score || (item.score === c1.score && item.timestamp < c1.timestamp)) {
      bySubject[normSub][sk] = item;
    }

    if (!byExam[normEx]) byExam[normEx] = {};
    const c2 = byExam[normEx][sk];
    if (!c2 || item.score > c2.score || (item.score === c2.score && item.timestamp < c2.timestamp)) {
      byExam[normEx][sk] = item;
    }
  };

  Object.values(raw.bySubject || {}).forEach((arr) => (arr || []).forEach(ingestRow));
  Object.values(raw.byExam || {}).forEach((arr) => (arr || []).forEach(ingestRow));

  const sortTop10 = (m) => Object.values(m).sort((a, b) => (b.score !== a.score ? b.score - a.score : (a.timestamp < b.timestamp ? -1 : 1))).slice(0, 10);

  const finalBySubject = {};
  const subjects = [];
  Object.keys(bySubject).sort().forEach((sub) => {
    const list = sortTop10(bySubject[sub]);
    if (list.length) {
      finalBySubject[sub] = list;
      subjectMap[sub] = {
        subject: sub,
        group: list[0].group,
        short_subject: list[0].short_subject,
        championName: list[0].name,
        championScore: list[0].score,
        championExam: list[0].exam_title,
        participantCount: Object.keys(bySubject[sub]).length,
      };
      subjects.push(subjectMap[sub]);
    }
  });

  const finalByExam = {};
  const exams = [];
  Object.keys(byExam).sort().reverse().forEach((ex) => {
    const list = sortTop10(byExam[ex]);
    if (list.length) {
      finalByExam[ex] = list;
      examMap[ex] = {
        exam_title: ex,
        group: list[0].group,
        subject: list[0].subject,
        championName: list[0].name,
        championScore: list[0].score,
        participantCount: Object.keys(byExam[ex]).length,
      };
      exams.push(examMap[ex]);
    }
  });

  return {
    status: "success",
    updatedAt: raw.updatedAt || formatTimestampNow(),
    subjects,
    exams,
    bySubject: finalBySubject,
    byExam: finalByExam,
  };
}

function getAllManifestSubjectsOrdered() {
  const seen = new Set();
  const out = [];
  (state.exams || []).forEach((e) => {
    const norm = normalizeTveSubjectLabel(e.title);
    if (!seen.has(norm)) {
      seen.add(norm);
      out.push(splitTveGroupAndSubject(norm));
    }
  });
  return out;
}

async function openLeaderboardView(preferredSubject = "", forceRefresh = false) {
  showView("leaderboardView");
  if (preferredSubject) {
    const norm = normalizeTveSubjectLabel(preferredSubject);
    state.lbMode = "subject";
    state.lbCategory = splitTveGroupAndSubject(norm).group;
    state.lbSelectedKey = norm;
  }
  await fetchLeaderboard(forceRefresh);
  renderLeaderboardView();
}

async function fetchLeaderboard(force = false) {
  const banner = document.getElementById("lbStatusBanner");
  const panel = document.getElementById("lbTablePanel");
  if (banner) banner.classList.add("hidden");

  if (!force && state.leaderboard) return;

  if (!isGasConfigured()) {
    state.leaderboard = buildLocalExamLeaderboard(state.history);
    if (banner) {
      banner.textContent = "目前為離線模式，顯示本機練習紀錄。";
      banner.classList.remove("hidden");
    }
    return;
  }

  if (panel) panel.innerHTML = '<p class="muted" style="padding:1rem 0;">正在載入雲端排行榜...</p>';
  try {
    const res = await callGas({ action: "getLeaderboard" });
    if (res.status !== "success") {
      throw new Error(res.message || "無法取得排行榜");
    }
    state.leaderboard = normalizeLeaderboardResponse(res);
  } catch (err) {
    state.leaderboard = buildLocalExamLeaderboard(state.history);
    if (banner) {
      banner.textContent = `⚠️ 無法取得雲端排行榜（${err.message}）。若尚未更新 Google Apps Script，請老師貼上新版 Code.gs 並部署新版本。`;
      banner.classList.remove("hidden");
    }
  }
}

function buildLocalExamLeaderboard(records) {
  const subjectBest = {};
  const examBest = {};
  (records || []).forEach((r) => {
    const name = String(r.name || r.account || "練習生").trim();
    const examTitle = String(r.exam_title || "").trim();
    const score = Number(r.score);
    if (!examTitle || isNaN(score)) return;
    const subject = normalizeTveSubjectLabel(examTitle);
    const { group, shortSubject } = splitTveGroupAndSubject(subject);
    const sk = String(r.account || name).toLowerCase();
    const entry = { name, score, total_questions: Number(r.total_questions) || 50, exam_title: examTitle, subject, group, short_subject: shortSubject, timestamp: r.timestamp || "" };
    if (!subjectBest[subject]) subjectBest[subject] = {};
    if (!subjectBest[subject][sk] || score > subjectBest[subject][sk].score) subjectBest[subject][sk] = entry;
    if (!examBest[examTitle]) examBest[examTitle] = {};
    if (!examBest[examTitle][sk] || score > examBest[examTitle][sk].score) examBest[examTitle][sk] = entry;
  });
  const top10 = (m) => Object.values(m).sort((a, b) => b.score - a.score).slice(0, 10);
  const bySubject = {};
  const subjects = [];
  Object.keys(subjectBest).sort().forEach((sub) => {
    const list = top10(subjectBest[sub]);
    if (list.length) {
      bySubject[sub] = list;
      subjects.push({ subject: sub, group: list[0].group, short_subject: list[0].short_subject, championName: list[0].name, championScore: list[0].score, championExam: list[0].exam_title, participantCount: Object.keys(subjectBest[sub]).length });
    }
  });
  const byExam = {};
  const exams = [];
  Object.keys(examBest).sort().reverse().forEach((ex) => {
    const list = top10(examBest[ex]);
    if (list.length) {
      byExam[ex] = list;
      exams.push({ exam_title: ex, group: list[0].group, subject: list[0].subject, championName: list[0].name, championScore: list[0].score, participantCount: Object.keys(examBest[ex]).length });
    }
  });
  return { status: "success", updatedAt: formatTimestampNow(), subjects, exams, bySubject, byExam };
}

function renderLeaderboardView() {
  const data = state.leaderboard;
  const catEl = document.getElementById("lbCategoryFilter");
  const champGrid = document.getElementById("lbChampionsGrid");
  const selectEl = document.getElementById("lbScopeSelect");
  const tabSub = document.getElementById("lbTabSubject");
  const tabEx = document.getElementById("lbTabExam");
  const updatedEl = document.getElementById("lbUpdatedAt");

  if (tabSub) tabSub.classList.toggle("active", state.lbMode === "subject");
  if (tabEx) tabEx.classList.toggle("active", state.lbMode === "exam");
  if (updatedEl) updatedEl.textContent = data && data.updatedAt ? `榜單最後更新：${data.updatedAt}` : "";

  const dataSubjects = (data && data.subjects) || [];
  const dataExams = (data && data.exams) || [];
  const dataSubjectMap = {};
  dataSubjects.forEach((s) => { dataSubjectMap[s.subject] = s; });

  // 填入群（類）別篩選器（包含 00 共同科目 數學A/B/C 與 01~20 各群專業一/二）
  const cats = (state.manifest && state.manifest.categories) || [];
  if (catEl) {
    const opts = ['<option value="all">全部群（類）別（有成績之科目）</option>'];
    cats.forEach((c) => {
      const hint = c.code === "00" ? "（國・英・數A/B/C）" : "（專業一・專業二）";
      opts.push(`<option value="${escapeHtml(c.name)}">${escapeHtml(c.code)} ${escapeHtml(c.name)}${hint}</option>`);
    });
    catEl.innerHTML = opts.join("");
    if (Array.from(catEl.options).some((o) => o.value === state.lbCategory)) {
      catEl.value = state.lbCategory;
    } else {
      state.lbCategory = "all";
      catEl.value = "all";
    }
  }

  // 建立要顯示的科目清單：選「全部」時優先顯示已有成績的科目；選特定群別時完整列出該群所有科目（含數學A/B/C與專業一/二）
  let displaySubjects = [];
  if (state.lbCategory === "all") {
    displaySubjects = dataSubjects.length
      ? dataSubjects
      : getAllManifestSubjectsOrdered().slice(0, 7).map((info) => ({
          subject: info.full, group: info.group, short_subject: info.shortSubject,
          championName: "", championScore: null, participantCount: 0
        }));
  } else {
    const manifestSubs = getAllManifestSubjectsOrdered().filter((info) => info.group === state.lbCategory);
    const seen = new Set();
    manifestSubs.forEach((info) => {
      seen.add(info.full);
      displaySubjects.push(dataSubjectMap[info.full] || {
        subject: info.full, group: info.group, short_subject: info.shortSubject,
        championName: "", championScore: null, participantCount: 0
      });
    });
    dataSubjects.filter((s) => s.group === state.lbCategory && !seen.has(s.subject)).forEach((s) => displaySubjects.push(s));
  }

  // 各科榜首卡片牆（明確標示【群別】科目，例如【商業與管理群】專業一、【共同科目】數學(A)）
  if (champGrid) {
    if (!displaySubjects.length) {
      champGrid.innerHTML = '<p class="muted">目前尚未有作答成績上榜，快去完成測驗搶下第一位榜首！</p>';
    } else {
      champGrid.innerHTML = displaySubjects.map((s) => {
        const active = state.lbMode === "subject" && state.lbSelectedKey === s.subject;
        const label = formatTveSubjectDisplay(s.subject);
        const hasChamp = Boolean(s.championName);
        return `
          <button type="button" class="lb-champ-card ${active ? "active" : ""}" data-subject="${escapeHtml(s.subject)}">
            <div class="lb-champ-sub">${escapeHtml(label)}</div>
            <div class="lb-champ-who">${hasChamp ? "👑 " + escapeHtml(s.championName) : "尚無人上榜"}</div>
            <div class="lb-champ-score">${hasChamp ? `${s.championScore} 分 <small>(${s.participantCount}人上榜)</small>` : "<small>快去搶下榜首！</small>"}</div>
          </button>
        `;
      }).join("");
      champGrid.querySelectorAll(".lb-champ-card").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.lbMode = "subject";
          state.lbSelectedKey = btn.dataset.subject;
          renderLeaderboardView();
        });
      });
    }
  }

  // 下拉選單項目（明確顯示【群別】科目）
  const filteredExams = state.lbCategory === "all"
    ? dataExams
    : dataExams.filter((e) => e.group === state.lbCategory);

  const items = state.lbMode === "subject"
    ? displaySubjects.map((s) => ({ key: s.subject, label: formatTveSubjectDisplay(s.subject) }))
    : filteredExams.map((e) => ({ key: e.exam_title, label: e.exam_title }));

  if (selectEl) {
    selectEl.innerHTML = items.length
      ? items.map((it) => `<option value="${escapeHtml(it.key)}">${escapeHtml(it.label)}</option>`).join("")
      : '<option value="">此群別尚無資料</option>';
    const validKeys = items.map((it) => it.key);
    if (state.lbSelectedKey && validKeys.includes(state.lbSelectedKey)) {
      selectEl.value = state.lbSelectedKey;
    } else if (validKeys.length) {
      state.lbSelectedKey = validKeys[0];
      selectEl.value = validKeys[0];
    } else {
      state.lbSelectedKey = "";
    }
  }

  renderLeaderboardTableOnly();
}

function renderLeaderboardTableOnly() {
  const panel = document.getElementById("lbTablePanel");
  const data = state.leaderboard;
  if (!panel) return;

  const list = !data || !state.lbSelectedKey
    ? []
    : (state.lbMode === "subject" ? (data.bySubject && data.bySubject[state.lbSelectedKey]) : (data.byExam && data.byExam[state.lbSelectedKey])) || [];

  if (!list.length) {
    panel.innerHTML = '<p class="muted" style="padding:1rem 0;">此項目目前尚無成績紀錄。</p>';
    return;
  }

  const medals = ["🥇", "🥈", "🥉"];
  const myName = state.user ? state.user.name : "";

  panel.innerHTML = `
    <div class="history-table-wrap">
      <table class="history-table lb-rank-table">
        <thead>
          <tr>
            <th style="width:72px;text-align:center;">名次</th>
            <th>姓名</th>
            <th>最高分</th>
            <th>試卷名稱</th>
            <th>更新時間</th>
          </tr>
        </thead>
        <tbody>
          ${list.map((row, idx) => {
            const rankHtml = idx < 3 ? `<span style="font-size:1.25rem;">${medals[idx]}</span>` : `<strong>#${idx + 1}</strong>`;
            const isMe = myName && row.name === myName;
            return `
              <tr class="${idx < 3 ? `lb-row-top-${idx + 1}` : ""} ${isMe ? "lb-row-me" : ""}">
                <td style="text-align:center;">${rankHtml}</td>
                <td><strong>${escapeHtml(row.name)}</strong>${isMe ? ' <span class="badge badge-blue">我</span>' : ""}</td>
                <td><span class="badge ${row.score >= 80 ? "badge-green" : "badge-blue"}">${row.score} 分</span></td>
                <td>${escapeHtml(row.exam_title)}</td>
                <td class="muted">${escapeHtml(String(row.timestamp || "").slice(0, 16))}</td>
              </tr>
            `;
          }).join("")}
        </tbody>
      </table>
    </div>
  `;
}
