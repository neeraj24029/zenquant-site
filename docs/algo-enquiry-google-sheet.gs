// Algo enquiries -> Google Sheet (for zenquantllp.com)
// 1. Create a Google Sheet, then Extensions > Apps Script. Paste this whole file and save.
// 2. Deploy > New deployment > Web app. Execute as: Me. Who has access: Anyone.
// 3. Copy the web app URL (ends in /exec) into ALGO_FORM.sheet in index.html.
var FIELDS = ['submitted', 'name', 'email', 'whatsapp', 'platform', 'broker', 'logic', 'consent'];

function doPost(e) {
  var sheet = SpreadsheetApp.getActiveSpreadsheet().getSheets()[0];
  if (sheet.getLastRow() === 0) sheet.appendRow(FIELDS);
  var d = JSON.parse(e.postData.contents);
  // Keep text as text: a leading = + - or @ would otherwise run as a formula
  sheet.appendRow(FIELDS.map(function (k) {
    var v = String(d[k] == null ? '' : d[k]).slice(0, 2000);
    return /^[=+\-@]/.test(v) ? "'" + v : v;
  }));
  return ContentService.createTextOutput('ok');
}
