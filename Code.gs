/**
 * 統測歷屆試題線上練習與錯題紀錄系統 - Google Apps Script 後端 (Code.gs)
 *
 * 【Google 試算表結構】
 * 1. 工作表名稱：Users
 *    欄位：account | password | name
 * 2. 工作表名稱：Records
 *    欄位：timestamp | account | name | exam_title | score | total_questions | wrong_details
 *
 * （若工作表尚未建立，程式首次執行時會自動建立工作表與標題列）
 *
 * 【部署為網頁應用程式步驟】
 * 1. 開啟您的 Google 試算表 → 點選上方選單「擴充功能」→「Apps Script」。
 * 2. 將本檔案程式碼完整貼入編輯器中並儲存（Ctrl+S）。
 * 3. 點選右上角「部署」→「新增部署作業」。
 * 4. 類型選擇「網頁應用程式」：
 *    - 執行身分：我（您的 Google 帳號）
 *    - 誰可以存取：所有人
 * 5. 點選「部署」並完成授權後，複製「網頁應用程式網址（Web app URL）」。
 * 6. 將該網址貼回前端 app.js（或 index.html）上方的 `const GAS_URL = "...";`。
 */

const SHEET_USERS = 'Users';
const SHEET_RECORDS = 'Records';

/**
 * 取得或自動建立指定工作表與標題列
 */
function getOrCreateSheet(sheetName, headers) {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  let sheet = ss.getSheetByName(sheetName);
  if (!sheet) {
    sheet = ss.insertSheet(sheetName);
    sheet.appendRow(headers);
    sheet.setFrozenRows(1);
  } else if (sheet.getLastRow() === 0) {
    sheet.appendRow(headers);
    sheet.setFrozenRows(1);
  }
  return sheet;
}

/**
 * 統一回傳 JSON 格式
 */
function jsonResponse(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

/**
 * GET 測試端點（亦支援 ?action=getLeaderboard 查詢各科前 10 名排行榜）
 */
function doGet(e) {
  try {
    const action = (e && e.parameter && e.parameter.action) ? String(e.parameter.action).trim() : '';
    if (action === 'getLeaderboard') {
      return handleGetLeaderboard();
    }
    return jsonResponse({
      status: 'ok',
      message: '統測歷屆試題線上練習與錯題紀錄系統 API 運作中'
    });
  } catch (err) {
    return jsonResponse({
      status: 'error',
      message: '伺服器處理失敗：' + (err && err.message ? err.message : String(err))
    });
  }
}

/**
 * POST 主入口（前端以 text/plain;charset=utf-8 傳送 JSON 字串以避免 CORS preflight）
 */
function doPost(e) {
  try {
    if (!e || !e.postData || !e.postData.contents) {
      return jsonResponse({ status: 'error', message: '未收到請求資料' });
    }

    const data = JSON.parse(e.postData.contents);
    const action = String(data.action || '').trim();

    switch (action) {
      case 'login':
        return handleLogin(data);
      case 'register':
        return handleRegister(data);
      case 'saveRecord':
        return handleSaveRecord(data);
      case 'getHistory':
        return handleGetHistory(data);
      case 'getLeaderboard':
        return handleGetLeaderboard();
      default:
        return jsonResponse({ status: 'error', message: '未知的 action：' + action });
    }
  } catch (err) {
    return jsonResponse({
      status: 'error',
      message: '伺服器處理失敗：' + (err && err.message ? err.message : String(err))
    });
  }
}

/**
 * 1. 登入驗證
 */
function handleLogin(data) {
  const account = String(data.account || '').trim();
  const password = String(data.password || '').trim();

  if (!account || !password) {
    return jsonResponse({ status: 'error', message: '請輸入帳號與密碼' });
  }

  const sheet = getOrCreateSheet(SHEET_USERS, ['account', 'password', 'name']);
  const rows = sheet.getDataRange().getValues();

  for (let i = 1; i < rows.length; i++) {
    const rowAcc = String(rows[i][0] || '').trim();
    const rowPwd = String(rows[i][1] || '').trim();
    const rowName = String(rows[i][2] || '').trim();
    if (rowAcc === account && rowPwd === password) {
      return jsonResponse({
        status: 'success',
        account: rowAcc,
        name: rowName || rowAcc
      });
    }
  }

  return jsonResponse({ status: 'error', message: '帳號或密碼錯誤' });
}

/**
 * 2. 學生註冊
 */
function handleRegister(data) {
  const account = String(data.account || '').trim();
  const password = String(data.password || '').trim();
  const name = String(data.name || '').trim();

  if (!account || !password || !name) {
    return jsonResponse({ status: 'error', message: '請完整填寫帳號、密碼與姓名' });
  }

  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const sheet = getOrCreateSheet(SHEET_USERS, ['account', 'password', 'name']);
    const rows = sheet.getDataRange().getValues();

    for (let i = 1; i < rows.length; i++) {
      if (String(rows[i][0] || '').trim() === account) {
        return jsonResponse({ status: 'error', message: '此帳號已被註冊，請更換其他帳號' });
      }
    }

    // 加上單引號前綴避免純數字帳號被試算表轉成數字格式而遺失前導零
    sheet.appendRow(["'" + account, "'" + password, name]);
    return jsonResponse({
      status: 'success',
      account: account,
      name: name
    });
  } finally {
    lock.releaseLock();
  }
}

/**
 * 3. 儲存作答紀錄與錯題明細
 */
function handleSaveRecord(data) {
  const account = String(data.account || '').trim();
  const name = String(data.name || '').trim();
  const examTitle = String(data.exam_title || '').trim();
  const score = Number(data.score);
  const totalQuestions = Number(data.total_questions);

  if (!account || !examTitle || isNaN(score) || isNaN(totalQuestions)) {
    return jsonResponse({ status: 'error', message: '作答紀錄欄位不完整' });
  }

  const timestamp = data.timestamp
    ? String(data.timestamp)
    : Utilities.formatDate(new Date(), 'Asia/Taipei', 'yyyy-MM-dd HH:mm:ss');

  const wrongDetails = typeof data.wrong_details === 'string'
    ? data.wrong_details
    : JSON.stringify(data.wrong_details || []);

  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const sheet = getOrCreateSheet(SHEET_RECORDS, [
      'timestamp',
      'account',
      'name',
      'exam_title',
      'score',
      'total_questions',
      'wrong_details'
    ]);

    sheet.appendRow([
      timestamp,
      "'" + account,
      name,
      examTitle,
      score,
      totalQuestions,
      wrongDetails
    ]);

    return jsonResponse({
      status: 'success',
      timestamp: timestamp
    });
  } finally {
    lock.releaseLock();
  }
}

/**
 * 4. 查詢學生歷史紀錄與錯題列表
 */
function handleGetHistory(data) {
  const account = String(data.account || '').trim();
  if (!account) {
    return jsonResponse({ status: 'error', message: '缺少帳號參數' });
  }

  const sheet = getOrCreateSheet(SHEET_RECORDS, [
    'timestamp',
    'account',
    'name',
    'exam_title',
    'score',
    'total_questions',
    'wrong_details'
  ]);
  const rows = sheet.getDataRange().getValues();
  const records = [];

  for (let i = 1; i < rows.length; i++) {
    const rowAcc = String(rows[i][1] || '').trim();
    if (rowAcc !== account) continue;

    let rawTime = rows[i][0];
    if (rawTime instanceof Date) {
      rawTime = Utilities.formatDate(rawTime, 'Asia/Taipei', 'yyyy-MM-dd HH:mm:ss');
    } else {
      rawTime = String(rawTime || '');
    }

    let wrongDetails = rows[i][6];
    if (typeof wrongDetails === 'string' && wrongDetails.trim().startsWith('[')) {
      try {
        wrongDetails = JSON.parse(wrongDetails);
      } catch (e) {
        // 保留原始文字
      }
    } else if (!wrongDetails) {
      wrongDetails = [];
    }

    records.push({
      timestamp: rawTime,
      account: rowAcc,
      name: String(rows[i][2] || '').trim(),
      exam_title: String(rows[i][3] || '').trim(),
      score: Number(rows[i][4]) || 0,
      total_questions: Number(rows[i][5]) || 50,
      wrong_details: wrongDetails
    });
  }

  // 由新到舊排序
  records.reverse();

  return jsonResponse({
    status: 'success',
    records: records
  });
}

/**
 * 5. 查詢各科與各試卷前 10 名排行榜（每人同科/同卷取最高分，明確區分群別專業一/二與數學A/B/C）
 */
function normalizeTveSubject_(examTitle) {
  let sub = String(examTitle || '').replace(/^\d+學年度\s*/, '').trim() || String(examTitle || '');
  // 相容早期僅商管群時期的舊紀錄（未標示群別的「專業一」「專業二」歸類為商業與管理群）
  if (sub === '專業一' || sub === '專業二') {
    sub = '商業與管理群 ' + sub;
  } else if (/^(國文|英文|數學\([ABC]\))$/.test(sub)) {
    sub = '共同科目 ' + sub;
  }
  return sub;
}

function handleGetLeaderboard() {
  const sheet = getOrCreateSheet(SHEET_RECORDS, [
    'timestamp',
    'account',
    'name',
    'exam_title',
    'score',
    'total_questions',
    'wrong_details'
  ]);
  const rows = sheet.getDataRange().getValues();
  const subjectBest = {};
  const examBest = {};

  for (let i = 1; i < rows.length; i++) {
    const rowAcc = String(rows[i][1] || '').trim();
    const rowName = String(rows[i][2] || '').trim() || rowAcc;
    const examTitle = String(rows[i][3] || '').trim();
    const score = Number(rows[i][4]);
    const totalQ = Number(rows[i][5]) || 50;

    if (!rowName || !examTitle || isNaN(score)) continue;

    let rawTime = rows[i][0];
    const ts = rawTime instanceof Date
      ? Utilities.formatDate(rawTime, 'Asia/Taipei', 'yyyy-MM-dd HH:mm:ss')
      : String(rawTime || '');

    const subject = normalizeTveSubject_(examTitle);
    const parts = subject.split(/\s+/);
    const groupName = parts.length >= 2 ? parts[0] : '共同科目';
    const shortSubject = parts.length >= 2 ? parts.slice(1).join(' ') : subject;
    const normalizedExamTitle = /^\d+學年度\s+/.test(examTitle)
      ? examTitle.replace(/^(\d+學年度)\s+.+$/, '$1 ' + subject)
      : examTitle;

    const studentKey = (rowAcc || rowName).toLowerCase();
    const entry = {
      name: rowName,
      score: score,
      total_questions: totalQ,
      exam_title: normalizedExamTitle,
      subject: subject,
      group: groupName,
      short_subject: shortSubject,
      timestamp: ts
    };

    if (!subjectBest[subject]) subjectBest[subject] = {};
    const curSub = subjectBest[subject][studentKey];
    if (!curSub || score > curSub.score || (score === curSub.score && ts < curSub.timestamp)) {
      subjectBest[subject][studentKey] = entry;
    }

    if (!examBest[normalizedExamTitle]) examBest[normalizedExamTitle] = {};
    const curEx = examBest[normalizedExamTitle][studentKey];
    if (!curEx || score > curEx.score || (score === curEx.score && ts < curEx.timestamp)) {
      examBest[normalizedExamTitle][studentKey] = entry;
    }
  }

  const sortTop10 = function(mapObj) {
    return Object.keys(mapObj)
      .map(function(k) { return mapObj[k]; })
      .sort(function(a, b) {
        if (b.score !== a.score) return b.score - a.score;
        return a.timestamp < b.timestamp ? -1 : (a.timestamp > b.timestamp ? 1 : 0);
      })
      .slice(0, 10);
  };

  const bySubject = {};
  const subjects = [];
  Object.keys(subjectBest).sort().forEach(function(sub) {
    const top10 = sortTop10(subjectBest[sub]);
    if (top10.length > 0) {
      bySubject[sub] = top10;
      subjects.push({
        subject: sub,
        group: top10[0].group,
        short_subject: top10[0].short_subject,
        championName: top10[0].name,
        championScore: top10[0].score,
        championExam: top10[0].exam_title,
        championTime: top10[0].timestamp,
        participantCount: Object.keys(subjectBest[sub]).length
      });
    }
  });

  const byExam = {};
  const exams = [];
  Object.keys(examBest).sort().reverse().forEach(function(ex) {
    const top10 = sortTop10(examBest[ex]);
    if (top10.length > 0) {
      byExam[ex] = top10;
      exams.push({
        exam_title: ex,
        group: top10[0].group,
        subject: top10[0].subject,
        championName: top10[0].name,
        championScore: top10[0].score,
        participantCount: Object.keys(examBest[ex]).length
      });
    }
  });

  return jsonResponse({
    status: 'success',
    updatedAt: Utilities.formatDate(new Date(), 'Asia/Taipei', 'yyyy-MM-dd HH:mm:ss'),
    subjects: subjects,
    exams: exams,
    bySubject: bySubject,
    byExam: byExam
  });
}
