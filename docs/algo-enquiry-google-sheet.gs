// Algo enquiries -> email + Google Sheet (for zenquantllp.com)
// 1. Create a Google Sheet, then Extensions > Apps Script. Paste this whole file.
// 2. Put your inbox in NOTIFY_TO below and save. (It stays in your Google account,
//    never on the website.)
// 3. Deploy > New deployment > Web app. Execute as: Me. Who has access: Anyone.
//    Approve the permissions Google asks for (Sheets and sending email as you).
// 4. Copy the web app URL (ends in /exec) into ALGO_FORM.sheet in index.html.
var NOTIFY_TO = 'YOUR_EMAIL_HERE';
var FIELDS = ['submitted', 'name', 'email', 'whatsapp', 'platform', 'broker', 'logic', 'consent'];

function doPost(e) {
  var d = JSON.parse(e.postData.contents);
  if (d._gotcha) return ContentService.createTextOutput('ok'); // bot filled the hidden field

  var row = FIELDS.map(function (k) {
    return String(d[k] == null ? '' : d[k]).slice(0, 2000);
  });

  var sheet = SpreadsheetApp.getActiveSpreadsheet().getSheets()[0];
  if (sheet.getLastRow() === 0) sheet.appendRow(FIELDS);
  // Keep text as text: a leading = + - or @ would otherwise run as a formula
  sheet.appendRow(row.map(function (v) { return /^[=+\-@]/.test(v) ? "'" + v : v; }));

  var body = FIELDS.map(function (k, i) { return k + ': ' + row[i]; }).join('\n');
  var opts = { name: 'ZenQuant website' };
  if (/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(row[2])) opts.replyTo = row[2];
  MailApp.sendEmail(NOTIFY_TO, 'Algo enquiry from ' + row[1], body, opts);

  return ContentService.createTextOutput('ok');
}
