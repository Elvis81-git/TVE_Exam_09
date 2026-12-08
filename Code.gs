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
 * GET 測試端點（方便瀏覽器直接開啟網址確認服務是否正常）
 */
function doGet() {
  return jsonResponse({
    status: 'ok',
    message: '統測歷屆試題線上練習與錯題紀錄系統 API 運作中'
  });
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
